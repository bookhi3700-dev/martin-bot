"""텔레그램 일일 요약 + 지난달 수익 돌파 알림

 - 매일 정한 시각(기본 08:00)에 한 번: 어제 실현손익·체결 횟수, 지금 전량 매도 시 손익, 이번 달 누적 vs 지난달
 - 이번 달 실현손익(Grid+Martin)이 지난달 합계를 처음 넘는 날 한 번: 축하 알림
거래소 API는 부르지 않습니다. 봇이 이미 들고 있는 통계(stats["daily"], stats["monthly"])와 마지막 시세만 씁니다.
보낸 날짜는 data/daily_report.json 에 적어 재시작해도 두 번 보내지 않습니다.
"""
import json
import os
import threading
import time
import traceback
from datetime import datetime, timedelta

import monthly

CHECK_SEC = 30
WEEKDAY = "월화수목금토일"


def won(v):
    return f"{v:+,.0f}원"


def prev_month(now):
    return (now.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")


class DailyReport:
    def __init__(self, bot, grid, data_dir):
        self.bot, self.grid = bot, grid
        self.path = os.path.join(data_dir, "daily_report.json")
        self.state = {"last_sent": "", "beat_month": ""}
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
        if not cfg.get("daily_summary_enabled", True):
            return
        today = now.strftime("%Y-%m-%d")
        if self.state.get("last_sent") == today:
            return
        hh, mm = (int(x) for x in str(cfg.get("daily_summary_time") or "08:00").split(":"))
        if (now.hour, now.minute) < (hh, mm):
            return
        if self.bot.telegram_raw(self.summary_text(now)):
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
        text = (f"🎉 이번 달 실현손익이 지난달을 넘었어요!\n"
                f"{now.month}월 지금까지 {won(cur)} — {int(prev_month(now)[5:])}월 전체 {won(last)}보다 {won(cur - last)}\n"
                f"(Grid + Martin 합계)")
        if self.bot.telegram_raw(text):
            self.state["beat_month"] = this_key
            self._save()

    # ---------- 요약 글 ----------
    def summary_text(self, now=None):
        now = now or datetime.now()
        y = now - timedelta(days=1)
        yk = y.strftime("%Y-%m-%d")
        lines = [f"📊 일일 요약 — {y.month}/{y.day}({WEEKDAY[y.weekday()]}) 하루"]

        gs, ms = self.grid.status(), self.bot.status()
        sections = []
        g_stats = [c["stats"] for c in gs["coins"]]
        if gs["coins"]:
            d = monthly.day_total(yk, *g_stats)
            hold = gs["total"]["hold_cost"]
            priced = all(c["price"] is not None for c in gs["coins"] if c["total"]["hold_qty"])
            sections.append(self._section(
                "Grid", gs["mode"], gs["running"], d, hold, gs["total"]["unrealized"] if priced else None,
                gs["total"]["monthly"].get(now.strftime("%Y-%m"), 0)))
        if ms["coins"]:
            d = monthly.day_total(yk, *(c["stats"] for c in ms["coins"]))
            hold = ms["total"]["cost"]
            priced = all(c["price"] is not None for c in ms["coins"] if c["position"]["step"])
            sections.append(self._section(
                "Martin", ms["mode"], ms["running"], d, hold, ms["total"]["pnl"] if priced else None,
                ms["total"]["monthly"].get(now.strftime("%Y-%m"), 0)))
        lines += sections or ["등록된 Grid·Martin이 없습니다."]

        m = monthly.merge(ms["total"]["monthly"], gs["total"]["monthly"])
        cur, last = m.get(now.strftime("%Y-%m"), 0), m.get(prev_month(now))
        lines.append("")
        lines.append(f"📅 {now.month}월 누적 {won(cur)} (Grid+Martin)")
        if last is not None:
            lm = int(prev_month(now)[5:])
            if last > 0 and cur > last:
                lines.append(f"🏆 {lm}월 전체 {won(last)}를 이미 넘었어요 ({won(cur - last)})")
            elif last > 0:
                lines.append(f"   {lm}월 전체 {won(last)} — {cur / last * 100:.0f}% 달성, {last - cur:,.0f}원 남음")
            else:
                lines.append(f"   {lm}월 전체 {won(last)}")
        return "\n".join(lines)

    @staticmethod
    def _section(name, mode, running, d, hold, unreal, month_sum):
        tag = f"[{name}·{'실전' if mode == 'live' else '모의'}]" + ("" if running else " (중지됨)")
        out = ["", tag,
               f"어제 실현 {won(d['p'])} · 체결 매수 {d['b']}회 / 매도 {d['s']}회"]
        if hold > 0:
            out.append(f"지금 전량 매도 시 {won(unreal)} (보유 원금 {hold:,.0f}원)" if unreal is not None
                       else f"지금 전량 매도 시 — (시세 없음, 보유 원금 {hold:,.0f}원)")
        else:
            out.append("보유 코인 없음")
        out.append(f"이번 달 {won(month_sum)}")
        return "\n".join(out)
