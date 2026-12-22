"""일별 손익: 과거 체결 기록 읽기, 평가손익 기록, 합계"""
import csv
import io
import os
from datetime import datetime

import bot as BM
import monthly
import profit_log as P
from conftest import BTC, Runner, new_grid


def write(path, head, rows):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows([head, *rows])


GH = ["시각", "구분", "칸", "체결가", "수량", "원화", "수수료", "손익"]
MH = ["시각", "구분", "사유", "체결가", "수량", "원화", "수수료", "단계", "평단가"]


class G:
    cfg = {"mode": "live", "exchange": "coinone"}

    def __init__(self, stats, unreal=-100.0, running=True, price=1.0):
        self.st, self.u, self.running, self.price = stats, unreal, running, price

    def status(self):
        return {**self.cfg, "running": self.running, "total": {"realized": self.st.get("realized", 0)},
                "coins": [{"sid": "BTC-2", "enabled": True, "price": self.price, "stats": self.st,
                           "total": {"hold_qty": 1, "hold_cost": 1000, "unrealized": self.u}}]}


class M:
    cfg = {"mode": "live", "exchange": "coinone"}

    def __init__(self, realized=0):
        self.r = realized

    def status(self):
        return {**self.cfg, "running": True, "total": {"realized": self.r}, "coins": []}


def test_martin_csv_profit_ignores_reset_cycle(sandbox):
    p = os.path.join(sandbox, "t.csv")
    write(p, MH, [["2026-10-01 10:00:00", "매수", "", 1, 1, 10000, 0, 1, 1], ["2026-10-01 11:00:00", "매수", "", 1, 1, 20000, 0, 2, 1],
                  ["2026-10-02 10:00:00", "매도", "", 1, 1, 30500, 0, 2, 1],
                  ["2026-10-03 10:00:00", "매수", "", 1, 1, 10000, 0, 1, 1],          # 기록 초기화로 매도 없이 끝난 사이클
                  ["2026-10-04 10:00:00", "매수", "", 1, 1, 10000, 0, 1, 1], ["2026-10-04 12:00:00", "매도", "", 1, 1, 10200, 0, 1, 1]])
    d = P.from_martin_csv(p)
    assert (d["2026-10-02"]["p"], d["2026-10-04"]["p"]) == (500, 200)
    assert d["2026-10-01"]["b"] == 2


def test_history_days_and_deleted_grid_and_undated(sandbox):
    write(os.path.join(sandbox, "grid_trades_live_coinone_BTC-2.csv"), GH,
          [["2026-12-01 01:00:00", "매수", 1, 1, 1, 1, 0, ""], ["2026-12-01 02:00:00", "매도", 1, 1, 1, 1, 0, 300],
           ["2026-12-03 02:00:00", "매도", 1, 1, 1, 1, 0, 301], ["2026-12-03 03:00:00", "정리 매도", "-", 1, 1, 1, 0, -50]])
    write(os.path.join(sandbox, "grid_trades_live_coinone_ETH.csv"), GH, [["2026-12-01 05:00:00", "매도", 1, 1, 1, 1, 0, 7]])
    write(os.path.join(sandbox, "grid_trades_paper_coinone_ETH.csv"), GH, [["2026-12-01 05:00:00", "매도", 1, 1, 1, 1, 0, 9999]])
    st = {"realized": 558 + 5000, "daily": {"2026-12-01": {"p": 300.4, "s": 1, "b": 0}}, "history": []}
    r = P.ProfitLog(M(), G(st), sandbox).build(datetime(2026, 12, 4))
    assert [(d["date"][-2:], d["p"], d["b"], d["s"]) for d in r["days"]] == [("01", 307, 1, 2), ("02", 0, 0, 0), ("03", 251, 0, 2), ("04", 0, 0, 0)]
    assert r["undated"] == 5000 and r["days"][-1]["cum"] == 5558
    assert all(d["unrealized"] is None and d["net"] is None for d in r["days"])


def test_snapshot_rolls_over_and_net(sandbox):
    g = G({"realized": 300, "daily": {"2026-12-23": {"p": 300, "s": 1, "b": 0}}, "history": []}, unreal=-1000)
    pl = P.ProfitLog(M(), g, sandbox)
    pl.snapshot(datetime(2026, 12, 22, 12, 0))
    g.u = -1500
    pl.snapshot(datetime(2026, 12, 22, 23, 55))
    assert not os.path.exists(pl.daily_path)
    g.u = -1200
    pl.snapshot(datetime(2026, 12, 23, 0, 5))
    g.running = False                         # 중지하면 오늘 적어 둔 값을 유지
    g.u = 0
    pl.snapshot(datetime(2026, 12, 23, 9, 0))
    d = pl.build(datetime(2026, 12, 23))["days"]
    assert [(x["unrealized"], x["du"], x["net"]) for x in d] == [(-1500, None, None), (-1200, 300, 600)]
    pl.snapshot(datetime(2026, 12, 24, 9, 0))  # 하루 종일 중지 → 0이 아니라 빈칸
    d = pl.build(datetime(2026, 12, 24))["days"]
    assert d[-1]["unrealized"] is None and d[-1]["net"] is None
    rows = list(csv.reader(io.StringIO(pl.csv_text("total", datetime(2026, 12, 24)).lstrip("\ufeff"))))
    assert rows[-1][0] == "2026-12-24" and rows[-1][7:] == ["", "", ""] and rows[2][9] == "600"


def test_with_real_bots(fx, sandbox):
    """실제 GridBot·Bot 과 붙여서: 합계가 대시보드 누적과 같고, 봇 상태를 바꾸지 않음"""
    g, b = new_grid(fx, [BTC]), BM.Bot()
    r = Runner(g, fx)
    r.tick()
    for p in (1015, 1035, 1005, 1045):
        fx.move(p)
        r.tick()
        for s in g.slots.values():
            s.last_price = p
    before = [dict(c) for c in g.slots["BTC"].state["cells"]]
    pl = P.ProfitLog(b, g, sandbox)
    pl.snapshot()
    out = pl.build()
    assert g.slots["BTC"].state["stats"]["round_trips"] > 0
    assert out["undated"] == 0
    assert abs(out["days"][-1]["cum"] - g.status()["total"]["realized"]) <= 1
    assert out["days"][-1]["p"] == round(monthly.day_total(out["days"][-1]["date"], g.slots["BTC"].state["stats"])["p"])
    assert before == [dict(c) for c in g.slots["BTC"].state["cells"]]
    assert "BTC" in pl.csv_text("coin")
