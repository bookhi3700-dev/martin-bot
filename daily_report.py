"""텔레그램 일일 요약 + 지난달 수익 돌파 알림

 - 매일 정한 시각(기본 08:00)에 한 번: 어제 실현손익·체결 횟수, 지금 전량 매도 시 손익, 이번 달 누적 vs 지난달
 - 이번 달 실현손익(Grid+Martin)이 지난달 합계를 처음 넘는 날 한 번: 축하 알림
 - 원금 회수율(누적 확정수익 ÷ 코인 매입금)이 100%가 되거나 안전 목표를 넘으면: 축하 알림
거래소 API는 부르지 않습니다. 봇이 이미 들고 있는 통계(stats["daily"], stats["monthly"])와 마지막 시세만 씁니다.
보낸 날짜는 data/daily_report.json 에 적어 재시작해도 두 번 보내지 않습니다.
"""
import html
import json
import os
import threading
import time
import traceback
import unicodedata
from datetime import datetime, timedelta

import monthly

CHECK_SEC = 30
WEEKDAY = "월화수목금토일"
REARM_PCT = 80      # 회수율이 이 아래로 내려갔다 와야 100% 알림을 다시 보냄 (100% 근처 반복 방지)
REARM_DAYS = 7      # 같은 알림을 다시 보내기까지 최소 날짜


def won(v):
    return f"{v:+,.0f}원"


def prev_month(now):
    return (now.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")


class DailyReport:
    def __init__(self, bot, grid, data_dir):
        self.bot, self.grid = bot, grid
        self.path = os.path.join(data_dir, "daily_report.json")
        self.state = {"last_sent": "", "beat_month": "",
                      "goal": {}, "safe": {}}   # {"on": 이미 알림, "at": 보낸 날짜}
        try:
            with open(self.path, encoding="utf-8") as f:
                self.state.update(json.load(f))
        except (OSError, ValueError):
            pass
        self.thread = None

    def _save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.state, f, ensure_ascii=False)
        os.replace(tmp, self.path)

    def start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self._loop, daemon=True)
            self.thread.start()

    def _loop(self):
        while True:
            try:
                self.check()
            except Exception:
                traceback.print_exc()
            time.sleep(CHECK_SEC)

    # ---------- 판단 ----------
    def check(self, now=None):
        cfg = self.bot.cfg
        if not cfg.get("telegram_token") or not cfg.get("telegram_chat_id"):
            return
        now = now or datetime.now()
        if cfg.get("month_beat_alert", True):
            self._check_beat(now)
        if cfg.get("recovery_alert", True):
            self._check_recovery(now)
        if not cfg.get("daily_summary_enabled", True):
            return
        today = now.strftime("%Y-%m-%d")
        if self.state.get("last_sent") == today:
            return
        hh, mm = (int(x) for x in str(cfg.get("daily_summary_time") or "08:00").split(":"))
        if (now.hour, now.minute) < (hh, mm):
            return
        if self.bot.telegram_raw(self.summary_text(now), html=True):
            self.state["last_sent"] = today
            self._save()

    def _months(self, now):
        m = monthly.merge(self.bot.status()["total"]["monthly"], self.grid.status()["total"]["monthly"])
        return m.get(now.strftime("%Y-%m"), 0), m.get(prev_month(now)), m

    def _check_beat(self, now):
        this_key = now.strftime("%Y-%m")
        if self.state.get("beat_month") == this_key:
            return
        cur, last, _ = self._months(now)
        if last is None or last <= 0 or cur <= last:
            return
        if self.bot.telegram_raw(self.beat_text(now, cur, last), html=True):
            self.state["beat_month"] = this_key
            self._save()

    # ---------- 원금 회수 ----------
    def recovery(self, now, gs=None, ms=None):
        """회수율 = 누적 확정수익 ÷ 코인 매입금(지금 들고 있는 코인을 산 금액). 평가손익은 넣지 않음.
        실전인 봇이 하나라도 있으면 모의투자 봇은 뺌. 수익도 보유도 없으면 None"""
        gs, ms = gs or self.grid.status(), ms or self.bot.status()
        bots = [(s, k) for s, k in ((gs, "hold_cost"), (ms, "cost")) if s["coins"] or s["total"]["realized"]]
        live = [b for b in bots if b[0]["mode"] == "live"]
        bots = live or bots
        profit = sum(s["total"]["realized"] for s, _ in bots)
        laid = sum(s["total"][k] for s, k in bots)
        if not profit and laid <= 0:
            return None
        return {"profit": profit, "laid": laid, "spare": profit - laid,
                "pct": profit / laid * 100 if laid > 0 else (100.0 if profit > 0 else 0.0),
                "pace": self._pace([c["stats"] for s, _ in bots for c in s["coins"]], now)}

    @staticmethod
    def _pace(stats_list, now):
        """최근 30일(기록이 짧으면 있는 날까지, 최소 7일) 확정수익을 월 단위로 → (날짜 수, 월 금액) 또는 None"""
        today = now.strftime("%Y-%m-%d")
        days = {d for st in stats_list for d in (st.get("daily") or {}) if d < today}
        if not days:
            return None
        n = min(30, (now.date() - datetime.strptime(min(days), "%Y-%m-%d").date()).days)
        if n < 7:
            return None
        keys = [(now - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(1, n + 1)]
        return n, sum(monthly.day_total(k, *stats_list)["p"] for k in keys) / n * 30

    def _check_recovery(self, now):
        r = self.recovery(now)
        if r is None:
            return
        safe = float(self.bot.cfg.get("recovery_safe_krw", 5000000))
        goal, best = self.state["goal"], self.state["safe"]
        changed = False
        if goal.get("on") and r["pct"] < REARM_PCT:
            goal["on"], changed = False, True
        if best.get("on") and r["spare"] < 0:
            best["on"], changed = False, True
        if changed:
            self._save()
        if r["laid"] <= 0:      # 전부 팔려 들고 있는 코인이 없는 순간은 달성으로 치지 않음
            return

        def due(s):
            return not s.get("on") and (not s.get("at") or
                                        (now.date() - datetime.strptime(s["at"], "%Y-%m-%d").date()).days >= REARM_DAYS)
        hit_safe = safe > 0 and r["spare"] >= safe and due(best)
        if not hit_safe and not (r["pct"] >= 100 and due(goal)):
            return
        if self.bot.telegram_raw(self.recovery_text(r, safe, hit_safe), html=True):
            done = {"on": True, "at": now.strftime("%Y-%m-%d")}
            self.state["goal"] = dict(done)
            if hit_safe:
                self.state["safe"] = dict(done)
            self._save()

    @staticmethod
    def recovery_text(r, safe, hit_safe=False):
        title = ("🏆 <b>안전 목표 달성! 원금을 회수하고도 넉넉합니다</b>" if hit_safe
                 else "🎉 <b>원금 회수 완료! 이제 번 돈으로만 굴러갑니다</b>")
        lines = [title, "", bar(r["pct"]), recovery_table(r)]
        if not hit_safe and safe > r["spare"]:
            lines.append(f"다음 목표: 남는 수익 {man(safe)} (안전)")
        lines.append("<i>Grid + Martin 합계 · 코인 매입금은 지금 들고 있는 코인 기준</i>")
        return "\n".join(lines)

    def _recovery_lines(self, now, gs, ms):
        r = self.recovery(now, gs, ms)
        if r is None:
            return []
        safe = float(self.bot.cfg.get("recovery_safe_krw", 5000000))
        state = ("🔵 회수 중" if r["spare"] < 0 else "🏆 안전" if safe > 0 and r["spare"] >= safe else "🟢 회수 완료")
        lines = ["", f"<b>▪ 원금 회수</b>  {state}", bar(r["pct"]), recovery_table(r)]
        if r["spare"] < 0 and r["pace"] and r["pace"][1] > 0:
            n, pace = r["pace"]
            left = -r["spare"] / pace
            when = "1개월 안에 회수" if left <= 1 else f"약 {left:.0f}개월 남음" if left < 60 else "5년 넘게 남음"
            lines.append(f"<i>최근 {n}일 속도(월 {man(pace)})면 {when}</i>")
        return lines

    @staticmethod
    def beat_text(now, cur, last):
        lm = int(prev_month(now)[5:])
        return "\n".join([
            f"🎉 <b>{now.month}월 수익, {lm}월 기록 돌파!</b>",
            "",
            table([(f"{now.month}월 지금까지", won(cur)),
                   (f"{lm}월 전체", won(last)),
                   ("초과", won(cur - last))]),
            "<i>Grid + Martin 합계</i>",
        ])

    # ---------- 요약 글 (텔레그램 HTML) ----------
    def summary_text(self, now=None):
        now = now or datetime.now()
        y = now - timedelta(days=1)
        yk, mk = y.strftime("%Y-%m-%d"), now.strftime("%Y-%m")
        gs, ms = self.grid.status(), self.bot.status()

        # 봇별 숫자 모으기 (계산은 예전과 같음)
        bots = []
        if gs["coins"]:
            priced = all(c["price"] is not None for c in gs["coins"] if c["total"]["hold_qty"])
            bots.append(dict(
                name="Grid", mode=gs["mode"], running=gs["running"],
                d=monthly.day_total(yk, *(c["stats"] for c in gs["coins"])),
                hold=gs["total"]["hold_cost"], unreal=gs["total"]["unrealized"] if priced else None,
                month=gs["total"]["monthly"].get(mk, 0)))
        if ms["coins"]:
            priced = all(c["price"] is not None for c in ms["coins"] if c["position"]["step"])
            bots.append(dict(
                name="Martin", mode=ms["mode"], running=ms["running"],
                d=monthly.day_total(yk, *(c["stats"] for c in ms["coins"])),
                hold=ms["total"]["cost"], unreal=ms["total"]["pnl"] if priced else None,
                month=ms["total"]["monthly"].get(mk, 0)))

        lines = [f"📊 <b>일일 요약 · {y.month}/{y.day}({WEEKDAY[y.weekday()]})</b>"]
        if not bots:
            lines += ["", "등록된 Grid·Martin이 없습니다."]
            return "\n".join(lines)
        lines.append(" · ".join(
            f"{b['name']} {'실전' if b['mode'] == 'live' else '모의'}" + ("" if b["running"] else " ⏸중지")
            for b in bots))

        # 1) 어제
        rows = [(b["name"], won(b["d"]["p"]), f"매수{b['d']['b']} 매도{b['d']['s']}") for b in bots]
        if len(bots) > 1:
            rows.append(("합계", won(sum(b["d"]["p"] for b in bots)), ""))
        lines += ["", "<b>▪ 어제 실현손익</b>", table(rows)]

        # 2) 이번 달 vs 지난달
        m = monthly.merge(ms["total"]["monthly"], gs["total"]["monthly"])
        cur, last = m.get(mk, 0), m.get(prev_month(now))
        rows = [(b["name"], won(b["month"])) for b in bots]
        if len(bots) > 1:
            rows.append(("합계", won(cur)))
        foot = ""
        if last is not None:
            lm = int(prev_month(now)[5:])
            rows.append((f"{lm}월 전체", won(last)))
            if last > 0 and cur > last:
                foot = f"🏆 {lm}월 기록 돌파! <b>{won(cur - last)}</b> 초과 🏆"
            elif last > 0:
                foot = f"🎯 {lm}월 대비 <b>{cur / last * 100:.0f}%</b> · {last - cur:,.0f}원 남음"
        lines += ["", f"<b>▪ {now.month}월 누적 실적</b>", table(rows)]
        if foot:
            lines.append(foot)

        # 3) 원금 회수
        lines += self._recovery_lines(now, gs, ms)

        # 4) 지금 전량 매도 시
        rows = []
        for b in bots:
            if b["hold"] <= 0:
                rows.append((b["name"], "보유 없음", ""))
            else:
                rows.append((b["name"], won(b["unreal"]) if b["unreal"] is not None else "시세 없음",
                             f"매입 {man(b['hold'])}"))
        lines += ["", "<b>▪ 지금 전량 매도 시</b>", table(rows)]
        return "\n".join(lines)


def man(v):
    """큰 금액을 짧게: 1,234,567 → 123.5만"""
    return f"{v / 10000:,.1f}만" if v >= 10000 else f"{v:,.0f}원"


def bar(pct):
    """회수율 막대 10칸. 100%가 되기 전에는 꽉 차 보이지 않게 내림"""
    n = max(0, min(10, int(pct // 10)))
    return "🟩" * n + "⬜" * (10 - n) + f"  <b>{max(0, int(pct))}%</b>"


def recovery_table(r):
    """인용 상자로 보냄. <pre>로 보내면 텔레그램 앱이 JSON 코드로 잘못 알아보고 제목과 색을 붙임"""
    rows = [("확정수익", man(r["profit"])), ("코인 매입금", man(r["laid"])), ("실제 투자금", man(max(0, -r["spare"])))]
    if r["spare"] >= 0:
        rows.append(("남는 수익", man(r["spare"])))
    return "<blockquote>" + "\n".join(f"{name} <b>{val}</b>" for name, val in rows) + "</blockquote>"


def _w(s):
    """고정폭 글꼴에서 차지하는 칸 수 (한글은 2칸)"""
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in s)


def table(rows):
    """[(이름, 금액, 메모?)] → 이름 왼쪽, 금액 오른쪽 정렬한 고정폭 블록"""
    nw = max(_w(r[0]) for r in rows)
    vw = max(_w(r[1]) for r in rows)
    out = []
    for r in rows:
        name, val = r[0], r[1]
        note = r[2] if len(r) > 2 else ""
        line = name + " " * (nw - _w(name)) + "  " + " " * (vw - _w(val)) + val
        if note:
            line += "  " + note
        out.append(html.escape(line.rstrip(), quote=False))
    return "<pre>" + "\n".join(out) + "</pre>"
