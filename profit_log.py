"""일별 손익 — 매일의 평가손익 기록과, 과거 체결 기록까지 합친 일별 표·CSV.

매매에는 관여하지 않고 읽기만 합니다. 거래소 API도 부르지 않습니다 (봇이 이미 들고 있는 마지막 시세 사용).

확정손익: 체결 CSV(grid_trades_*, trades_*)와 봇의 stats["daily"], 매매 기록에서 날짜별로 계산 → 과거도 나옴
평가손익: 저장된 적이 없어 이 기능을 넣은 날부터 쌓임
  data/pnl_today.json  오늘 값. 10분마다 덮어씀 (그날 마지막 값이 그날의 평가손익)
  data/pnl_daily.csv   지난 날. 날짜가 바뀔 때 한 번만 덧붙임
"""
import csv
import glob
import io
import json
import os
import threading
import time
import traceback
from datetime import datetime, timedelta

SNAP_SEC = 600
FIELDS = ["date", "time", "bot", "mode", "exchange", "name", "price", "cost", "unrealized"]


# ---------- 확정손익: 기록 → {날짜: {"p": 손익, "s": 매도 수, "b": 매수 수}} ----------
def _rows(path):
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))
    except (OSError, ValueError, csv.Error):
        return []


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _day(out, ts):
    return out.setdefault(str(ts)[:10], {"p": 0.0, "s": 0, "b": 0})


def from_grid_csv(path):
    out = {}
    for r in _rows(path):
        ts, side = r.get("시각"), r.get("구분") or ""
        if not ts:
            continue
        if side == "매수":
            _day(out, ts)["b"] += 1
        elif side.endswith("매도"):
            p = _num(r.get("손익"))
            if p is not None:
                e = _day(out, ts)
                e["p"] += p
                e["s"] += 1
    return out


def from_martin_csv(path):
    """Martin CSV에는 손익 열이 없으므로 '매도 금액 - 그 사이클의 매수 금액 합'으로 계산.
    1단계 매수가 나오면 새 사이클로 봄 (중간에 기록 초기화를 했어도 섞이지 않게)."""
    out, cost, known = {}, 0.0, False
    for r in _rows(path):
        ts, side, krw = r.get("시각"), r.get("구분"), _num(r.get("원화"))
        if not ts or krw is None:
            continue
        if side == "매수":
            if _num(r.get("단계")) == 1:
                cost, known = 0.0, True
            cost += krw
            _day(out, ts)["b"] += 1
        elif side == "매도":
            if known:
                e = _day(out, ts)
                e["p"] += krw - cost
                e["s"] += 1
            cost, known = 0.0, False
    return out


def from_history(history, key):
    out = {}
    for h in history or []:
        if h.get(key) and h.get("profit") is not None:
            e = _day(out, h[key])
            e["p"] += h["profit"]
            e["s"] += 1
    return out


def best_of(*sources):
    """날짜마다 매도 건수가 가장 많은(=빠진 게 없는) 기록을 씀. 같으면 앞에 적은 쪽."""
    out = {}
    for d in set().union(*sources):
        es = [s[d] for s in sources if d in s]
        top = max(es, key=lambda e: e.get("s", 0))
        out[d] = {"p": round(top.get("p", 0), 2), "s": top.get("s", 0), "b": max(e.get("b", 0) for e in es)}
    return out


class ProfitLog:
    def __init__(self, bot, grid, data_dir):
        self.bot, self.grid, self.dir = bot, grid, data_dir
        self.today_path = os.path.join(data_dir, "pnl_today.json")
        self.daily_path = os.path.join(data_dir, "pnl_daily.csv")
        self.lock = threading.Lock()
        self.thread = None

    def start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self._loop, daemon=True)
            self.thread.start()

    def _loop(self):
        time.sleep(60)            # 켜진 직후에는 시세가 없으므로 잠깐 기다림
        while True:
            try:
                self.snapshot()
            except Exception:
                traceback.print_exc()
            time.sleep(SNAP_SEC)

    # ---------- 평가손익 기록 ----------
    def _current(self):
        """[{bot, mode, exchange, name, price, cost, unrealized}] — 지금 시세를 모르면(중지·꺼 둔 코인) unrealized 는 None"""
        gs, ms, out = self.grid.status(), self.bot.status(), []
        for c in gs["coins"]:
            t = c["total"]
            known = not t["hold_qty"] or (gs["running"] and c["enabled"] and c["price"] is not None)
            out.append({"bot": "Grid", "mode": gs["mode"], "exchange": gs["exchange"], "name": c["sid"], "price": c["price"],
                        "cost": round(t["hold_cost"]), "unrealized": round(t["unrealized"] or 0) if known else None})
        for c in ms["coins"]:
            p = c["position"]
            known = not p["step"] or (ms["running"] and c["enabled"] and p["pnl"] is not None)
            out.append({"bot": "Martin", "mode": ms["mode"], "exchange": ms["exchange"], "name": c["coin"], "price": c["price"],
                        "cost": round(p["cost"]), "unrealized": round(p["pnl"] or 0) if known else None})
        return out

    def _load_today(self):
        try:
            with open(self.today_path, encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) and d.get("date") else {}
        except (OSError, ValueError):
            return {}

    def _write_daily(self, rows):
        new = not os.path.exists(self.daily_path)
        with open(self.daily_path, "a", encoding="utf-8-sig" if new else "utf-8", newline="") as f:
            w = csv.DictWriter(f, FIELDS, extrasaction="ignore")
            if new:
                w.writeheader()
            w.writerows(rows)

    def snapshot(self, now=None):
        now = now or datetime.now()
        day, cur = now.strftime("%Y-%m-%d"), self._current()
        key = lambda r: (r["bot"], r["mode"], r["exchange"], r["name"])
        with self.lock:
            old = self._load_today()
            if old and old["date"] != day:
                self._write_daily(old["rows"])   # 날짜가 바뀜 → 어제 마지막 값을 확정
                old = {}
            prev = {key(r): r for r in old.get("rows", [])}
            rows = []
            for r in cur:
                r.update(date=day, time=now.strftime("%H:%M"))
                p = prev.get(key(r))
                # 지금 시세를 모르면 오늘 앞서 적어 둔 값을 유지
                rows.append(p if r["unrealized"] is None and p and p["unrealized"] is not None else r)
            tmp = self.today_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"date": day, "rows": rows}, f, ensure_ascii=False)
            os.replace(tmp, self.today_path)

    def _unrealized(self):
        """{날짜: {(봇, 이름): 평가손익 또는 None}} — 지금 쓰는 모드·거래소만"""
        with self.lock:
            rows = _rows(self.daily_path) + self._load_today().get("rows", [])
        use = {"Grid": (self.grid.cfg["mode"], self.grid.cfg["exchange"]), "Martin": (self.bot.cfg["mode"], self.bot.cfg["exchange"])}
        out = {}
        for r in rows:
            if use.get(r.get("bot")) == (r.get("mode"), r.get("exchange")):
                out.setdefault(r["date"], {})[r["bot"], r["name"]] = _num(r.get("unrealized"))
        return out

    # ---------- 합치기 ----------
    def _realized(self, gs, ms):
        """{(봇, 이름): {날짜: {p, s, b}}} — 삭제한 코인도 체결 CSV가 남아 있으면 포함"""
        out = {}
        for name, st, prefix, parse, hk in (("Grid", gs, "grid_trades_", from_grid_csv, "at"),
                                            ("Martin", ms, "trades_", from_martin_csv, "ended_at")):
            pre = os.path.join(self.dir, f"{prefix}{st['mode']}_{st['exchange']}_")
            files = {p[len(pre):-4]: p for p in glob.glob(glob.escape(pre) + "*.csv")}
            stats = {c["sid"] if name == "Grid" else c["coin"]: c["stats"] for c in st["coins"]}
            for sid in set(files) | set(stats):
                s = stats.get(sid) or {}
                out[name, sid] = best_of(s.get("daily") or {}, from_history(s.get("history"), hk),
                                         parse(files[sid]) if sid in files else {})
        return out

    def build(self, now=None):
        """{"days": [일별 합계], "coins": [일별·코인별], "undated": 날짜를 알 수 없는 확정손익}"""
        today = (now or datetime.now()).strftime("%Y-%m-%d")
        gs, ms = self.grid.status(), self.bot.status()
        real, unr = self._realized(gs, ms), self._unrealized()
        dates = {d for v in real.values() for d in v} | set(unr)
        n = sum(e["s"] for v in real.values() for e in v.values())
        undated = gs["total"]["realized"] + ms["total"]["realized"] - sum(e["p"] for v in real.values() for e in v.values())
        if abs(undated) <= max(10, n * 0.5):    # CSV는 원 단위로 반올림해 적으므로 그만큼의 차이는 무시
            undated = 0
        undated = round(undated)
        if not dates:
            return {"days": [], "coins": [], "undated": undated}
        d, end, days, coins = datetime.strptime(min(dates), "%Y-%m-%d"), max(max(dates), today), [], []
        cum, cum_c, prev = undated, {}, None
        while (k := d.strftime("%Y-%m-%d")) <= end:
            u = unr.get(k)
            row = {"date": k, "Grid": 0.0, "Martin": 0.0, "b": 0, "s": 0}
            for key in sorted(set(real) | set(u or {})):
                e = real.get(key, {}).get(k)
                if e:
                    row[key[0]] += e["p"]
                    row["b"] += e["b"]
                    row["s"] += e["s"]
                    cum_c[key] = cum_c.get(key, 0) + e["p"]
                if e or (u and key in u):
                    coins.append({"date": k, "bot": key[0], "name": key[1], "p": round(e["p"]) if e else 0,
                                  "cum": round(cum_c.get(key, 0)), "b": e["b"] if e else 0, "s": e["s"] if e else 0,
                                  "unrealized": u.get(key) if u else None})
            row["p"] = row["Grid"] + row["Martin"]
            cum += row["p"]
            row["cum"] = cum
            # 하나라도 모르는 값이 있으면 합계를 비워 둠 (일부만 더한 숫자를 전체로 오해하지 않게)
            un = sum(u.values()) if u and None not in u.values() else None
            row["unrealized"] = un
            row["du"] = un - prev if un is not None and prev is not None else None
            row["net"] = row["p"] + row["du"] if row["du"] is not None else None
            prev = un
            days.append({a: round(b) if isinstance(b, float) else b for a, b in row.items()})
            d += timedelta(days=1)
        return {"days": days, "coins": coins, "undated": undated}

    def csv_text(self, kind, now=None):
        r, f = self.build(now), io.StringIO()
        w, z = csv.writer(f), lambda v: "" if v is None else round(v)
        if kind == "coin":
            w.writerow(["날짜", "봇", "코인", "확정손익", "누적 확정손익", "매수 횟수", "매도 횟수", "평가손익"])
            for x in r["coins"]:
                w.writerow([x["date"], x["bot"], x["name"], x["p"], x["cum"], x["b"], x["s"], z(x["unrealized"])])
        else:
            w.writerow(["날짜", "Grid 확정손익", "Martin 확정손익", "확정손익 합계", "누적 확정손익", "매수 횟수", "매도 횟수",
                        "평가손익", "평가손익 변화", "실제 손익(확정+평가 변화)"])
            if r["undated"]:
                w.writerow(["날짜 모름", "", "", r["undated"], r["undated"], "", "", "", "", ""])
            for x in r["days"]:
                w.writerow([x["date"], x["Grid"], x["Martin"], x["p"], x["cum"], x["b"], x["s"],
                            z(x["unrealized"]), z(x["du"]), z(x["net"])])
        return "\ufeff" + f.getvalue()
