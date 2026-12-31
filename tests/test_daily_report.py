"""텔레그램 일일 요약·돌파 알림 글 모양 (HTML 서식, 정렬)"""
from datetime import datetime

import daily_report as D


class _Grid:
    def status(self):
        return {"coins": [{"stats": {"daily": {"2026-12-10": {"p": 12345.6, "b": 3, "s": 4}}},
                           "price": 1.0, "total": {"hold_qty": 1}}],
                "mode": "live", "running": True,
                "total": {"hold_cost": 1234567, "unrealized": -5230, "realized": 900000,
                          "monthly": {"2026-12": 152300, "2026-11": 180000}}}


class _Martin:
    cfg = {}

    def status(self):
        return {"coins": [{"stats": {"daily": {"2026-12-10": {"p": -1200, "b": 1, "s": 0}}},
                           "price": None, "position": {"step": 2}}],
                "mode": "paper", "running": False,
                "total": {"cost": 500000, "pnl": 3100, "realized": 50000, "monthly": {"2026-12": 30500, "2026-11": 20000}}}


def _report():
    r = D.DailyReport.__new__(D.DailyReport)
    r.grid, r.bot = _Grid(), _Martin()
    return r


def test_summary_sections_and_numbers():
    t = _report().summary_text(datetime(2026, 12, 11, 8, 0))
    assert t.startswith("📊 <b>일일 요약 · 12/10(목)</b>")
    assert "Martin 모의 ⏸중지" in t
    assert "+11,146원" in t                    # 어제 합계
    assert "<b>▪ 12월 누적 실적</b>" in t
    assert "+182,800원" in t and "11월 전체" in t
    assert "91%" in t and "17,200원 남음" in t
    assert "시세 없음" in t                     # Martin 시세 없음
    assert t.count("<pre>") == t.count("</pre>") == 3
    assert t.count("<blockquote>") == t.count("</blockquote>") == 1
    assert "매입 123.5만" in t and "원금 123.5만" not in t


def test_summary_beat_line_has_trophy_on_both_ends():
    r = _report()
    st = r.grid.status()
    st["total"]["monthly"]["2026-12"] = 300000
    r.grid.status = lambda: st
    t = r.summary_text(datetime(2026, 12, 11, 8, 0))
    assert "🏆 11월 기록 돌파! <b>+130,500원</b> 초과 🏆" in t.split("\n")


def test_table_right_aligns_values_with_korean_labels():
    block = D.table([("Grid", "+1원"), ("11월 전체", "+200,000원")])
    a, b = block[len("<pre>"):-len("</pre>")].split("\n")
    assert D._w(a) == D._w(b)


def test_beat_text():
    t = D.DailyReport.beat_text(datetime(2026, 12, 11), 210000, 200000)
    assert "12월 수익, 11월 기록 돌파" in t and "+10,000원" in t


# ---------- 원금 회수 ----------
NOW = datetime(2026, 12, 28, 8, 0)


class _Bot:
    """status()만 있는 가짜 Grid/Martin + 텔레그램 받는 곳"""
    def __init__(self, key, laid, realized, mode="live", daily=None, ok=True):
        self.key, self.laid, self.realized, self.mode, self.ok = key, laid, realized, mode, ok
        self.daily, self.sent = daily or {}, []
        self.cfg = {"telegram_token": "t", "telegram_chat_id": "1", "daily_summary_enabled": False,
                    "month_beat_alert": False, "recovery_alert": True, "recovery_safe_krw": 5000000}

    def status(self):
        return {"coins": [{"stats": {"daily": self.daily}}], "mode": self.mode, "running": True,
                "total": {self.key: self.laid, "realized": self.realized, "monthly": {}}}

    def telegram_raw(self, text, html=False):
        if self.ok:
            self.sent.append(text)
        return self.ok


def _rec(tmp_path, g_laid, g_real, m_laid=0, m_real=0, **kw):
    grid, martin = _Bot("hold_cost", g_laid, g_real), _Bot("cost", m_laid, m_real, **kw)
    return D.DailyReport(martin, grid, str(tmp_path)), grid, martin


def test_recovery_adds_grid_and_martin(tmp_path):
    r = _rec(tmp_path, 6500000, 4000000, 1500000, 1040000)[0].recovery(NOW)
    assert (r["laid"], r["profit"], r["spare"], int(r["pct"])) == (8000000, 5040000, -2960000, 63)


def test_recovery_block_labels():
    base = {"profit": 801000, "laid": 14251000, "spare": -13450000}
    assert D.recovery_table(base) == ("<blockquote>확정수익 <b>80.1만</b>\n코인 매입금 <b>1,425.1만</b>\n"
                                      "실제 투자금 <b>1,345.0만</b></blockquote>")
    done = D.recovery_table({"profit": 200000, "laid": 100000, "spare": 100000})
    assert "실제 투자금 <b>0원</b>" in done and "남는 수익 <b>10.0만</b>" in done


def test_recovery_ignores_paper_bot_when_other_is_live(tmp_path):
    r = _rec(tmp_path, 1000000, 500000, 9000000, 9000000, mode="paper")[0].recovery(NOW)
    assert (r["laid"], r["profit"]) == (1000000, 500000)


def test_recovery_none_when_nothing_yet_and_full_when_all_sold(tmp_path):
    assert _rec(tmp_path, 0, 0)[0].recovery(NOW) is None
    assert _rec(tmp_path, 0, 1000)[0].recovery(NOW)["pct"] == 100


def test_pace_uses_days_available(tmp_path):
    daily = {f"2026-12-{d:02d}": {"p": 10000, "s": 1, "b": 1} for d in range(18, 29)}   # 28일(오늘)은 제외 → 10일
    rep, grid, _ = _rec(tmp_path, 1000000, 700000)
    grid.daily = daily
    assert rep.recovery(NOW)["pace"] == (10, 300000)
    t = "\n".join(rep._recovery_lines(NOW, None, None))
    assert "🔵 회수 중" in t and "최근 10일 속도(월 30.0만)면 1개월 안에 회수" in t and "<b>70%</b>" in t


def test_goal_alert_once_survives_restart_and_rearms(tmp_path):
    rep, grid, martin = _rec(tmp_path, 9980000, 10030000)
    rep.check(NOW)
    rep.check(NOW)
    assert len(martin.sent) == 1 and "원금 회수 완료" in martin.sent[0] and "다음 목표: 남는 수익 500.0만" in martin.sent[0]
    rep = D.DailyReport(martin, grid, str(tmp_path))          # 재시작
    grid.laid = 11000000                                       # 91% → 다시 100%: 반복 안 함
    rep.check(datetime(2027, 1, 20))
    grid.laid = 9980000
    rep.check(datetime(2027, 1, 20))
    assert len(martin.sent) == 1
    grid.laid = 14000000                                       # 72% → 다시 100%: 알림
    rep.check(datetime(2027, 1, 21))
    grid.laid = 9980000
    rep.check(datetime(2027, 1, 22))
    assert len(martin.sent) == 2


def test_safe_goal_and_skips(tmp_path):
    rep, grid, martin = _rec(tmp_path, 7000000, 12000000)
    rep.check(NOW)
    rep.check(NOW)
    assert len(martin.sent) == 1 and "안전 목표 달성" in martin.sent[0]      # 100% 알림과 겹쳐 두 번 오지 않음
    (tmp_path / "x").mkdir()
    rep, grid, martin = _rec(tmp_path / "x", 0, 12000000)                   # 코인 매입금 0원이면 알리지 않음
    rep.check(NOW)
    assert not martin.sent


def test_goal_alert_retries_when_telegram_fails_and_can_be_off(tmp_path):
    rep, grid, martin = _rec(tmp_path, 100, 200, ok=False)
    rep.check(NOW)
    martin.ok = True
    rep.check(NOW)
    assert len(martin.sent) == 1
    (tmp_path / "off").mkdir()
    rep, grid, martin = _rec(tmp_path / "off", 100, 200)
    martin.cfg["recovery_alert"] = False
    rep.check(NOW)
    assert not martin.sent
