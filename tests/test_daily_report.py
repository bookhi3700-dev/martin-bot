"""텔레그램 일일 요약·돌파 알림 글 모양 (HTML 서식, 정렬)"""
from datetime import datetime

import daily_report as D


class _Grid:
    def status(self):
        return {"coins": [{"stats": {"daily": {"2026-12-10": {"p": 12345.6, "b": 3, "s": 4}}},
                           "price": 1.0, "total": {"hold_qty": 1}}],
                "mode": "live", "running": True,
                "total": {"hold_cost": 1234567, "unrealized": -5230,
                          "monthly": {"2026-12": 152300, "2026-11": 180000}}}


class _Martin:
    cfg = {}

    def status(self):
        return {"coins": [{"stats": {"daily": {"2026-12-10": {"p": -1200, "b": 1, "s": 0}}},
                           "price": None, "position": {"step": 2}}],
                "mode": "paper", "running": False,
                "total": {"cost": 500000, "pnl": 3100, "monthly": {"2026-12": 30500, "2026-11": 20000}}}


def _report():
    r = D.DailyReport.__new__(D.DailyReport)
    r.grid, r.bot = _Grid(), _Martin()
    return r


def test_summary_sections_and_numbers():
    t = _report().summary_text(datetime(2026, 12, 11, 8, 0))
    assert t.startswith("📊 <b>일일 요약 · 12/10(목)</b>")
    assert "Martin 모의 ⏸중지" in t
    assert "+11,146원" in t                    # 어제 합계
    assert "+182,800원" in t and "11월 전체" in t
    assert "91%" in t and "17,200원 남음" in t
    assert "시세 없음" in t                     # Martin 시세 없음
    assert t.count("<pre>") == t.count("</pre>") == 3


def test_table_right_aligns_values_with_korean_labels():
    block = D.table([("Grid", "+1원"), ("11월 전체", "+200,000원")])
    a, b = block[len("<pre>"):-len("</pre>")].split("\n")
    assert D._w(a) == D._w(b)


def test_beat_text():
    t = D.DailyReport.beat_text(datetime(2026, 12, 11), 210000, 200000)
    assert "12월 수익, 11월 기록 돌파" in t and "+10,000원" in t
