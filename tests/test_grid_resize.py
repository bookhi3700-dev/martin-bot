"""실행 중 칸 추가·빼기 (위·아래)"""
from conftest import BTC, Runner, new_grid


def setup(fx, grids=5):
    g = new_grid(fx, [{**BTC, "grids": grids}])
    r = Runner(g, fx)
    r.tick(); fx.move(1025); r.tick()               # 1030 칸 매도 대기(보유)
    return g, r, g.slots["BTC"]


def cells(s):
    return [(round(c["buy"], 1), c["st"], c["cid"]) for c in s.state["cells"]]


def test_add_cells_below_and_above_live(fx):
    g, r, s = setup(fx)
    snap = cells(s)
    open_before = {k for k, o in fx.o.items() if o["state"] == "open"}
    c0 = dict(g.cfg["coins"][0])
    assert g.update_config({"coins": [{**c0, "lower": 980.3, "grids": 8}]}) == []   # 아래 2칸 + 위 1칸
    r.prep()
    after = cells(s)
    assert len(after) == 8 and after[2:7] == snap
    assert [c["i"] for c in s.state["cells"]] == list(range(8))
    assert all(fx.o[k]["state"] == "open" for k in open_before)                       # 기존 주문 그대로
    r.tick()
    assert s.state["cells"][0]["st"] == "buy" and s.state["cells"][1]["st"] == "buy"


def test_lower_snaps_to_gap(fx):
    g, r, s = setup(fx)
    c0 = dict(g.cfg["coins"][0])
    errs = g.update_config({"coins": [{**c0, "lower": 975, "grids": 9}]})             # 칸 간격에 안 맞음
    assert errs and "칸 간격" in errs[0]


def test_gap_change_refused_while_running(fx):
    g, r, s = setup(fx)
    errs = g.update_config({"coins": [{**g.cfg["coins"][0], "gap_pct": 1.5}]})
    assert errs and "중지" in errs[0]


def test_extend_below_stop_loss_refused(fx):
    g, r, s = setup(fx)
    c1 = {**g.cfg["coins"][0], "stop_loss_enabled": True, "stop_loss_price": 985}
    assert g.update_config({"coins": [c1]}) == []
    assert g.update_config({"coins": [{**c1, "lower": 980.3, "grids": 7}]})          # 새 하단이 손절가 아래


def test_remove_top_and_bottom_cells_live(fx):
    g, r, s = setup(fx, grids=6)
    c0 = dict(g.cfg["coins"][0])
    assert g.update_config({"coins": [{**c0, "grids": 5}]}) == []                     # 위 1칸 빼기
    r.prep()
    assert len(s.state["cells"]) == 5

    c0 = dict(g.cfg["coins"][0])
    cid0 = s.state["cells"][0]["cid"]
    assert s.state["cells"][0]["st"] == "buy"
    sell_cid = [c["cid"] for c in s.state["cells"] if c["st"] == "sell"][0]
    assert g.update_config({"coins": [{**c0, "lower": 1010.2, "grids": 4}]}) == []    # 아래 1칸 빼기
    r.prep()
    assert fx.o[cid0]["state"] == "cancel"                                             # 빼는 칸 매수 주문 취소
    assert fx.o[sell_cid]["state"] == "open"                                           # 보유 칸 매도 주문 그대로
    assert len(s.state["cells"]) == 4 and [c["i"] for c in s.state["cells"]] == [0, 1, 2, 3]
    assert s.state["levels"][0] == 1010.0


def test_cannot_remove_cell_holding_coin(fx):
    g, r, s = setup(fx)
    hi = [c["i"] for c in s.state["cells"] if c["st"] == "sell"][0]
    errs = g.update_config({"coins": [{**g.cfg["coins"][0], "grids": hi}]})
    assert errs and "코인을 들고" in errs[0]


def test_buy_filled_during_removal_reverts(fx):
    g, r, s = setup(fx)
    c0 = dict(g.cfg["coins"][0])
    assert s.state["cells"][0]["st"] == "buy"
    fx.cancel_order = lambda cid, m: fx.o[cid].update(state="done")                    # 취소 직전 체결
    assert g.update_config({"coins": [{**c0, "lower": c0["lower"] * 1.01, "grids": 4}]}) == []
    r.prep()
    assert len(s.state["cells"]) == 5 and s.state["cells"][0]["st"] == "hold"
    assert g.cfg["coins"][0]["grids"] == 5                                             # 설정도 되돌림
    assert abs(g.cfg["coins"][0]["lower"] - s.state["levels"][0]) < 1e-9
