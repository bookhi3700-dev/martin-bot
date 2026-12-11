"""실행 중 그리드 통째 삭제"""
import grid_bot as GB
from conftest import BTC, Runner, new_grid

G1, G2, G5 = BTC, {**BTC, "tag": "2"}, {**BTC, "tag": "5"}


def test_delete_grid_with_only_buy_orders(fx):
    g = new_grid(fx, [G1, G2, G5])
    r = Runner(g, fx)
    r.tick()
    cids = [c["cid"] for c in g.slots["BTC-5"].state["cells"] if c["cid"]]
    assert g.update_config({"coins": [G1, G2]}) == []
    r.tick(1)
    assert "BTC-5" not in g.slots and "BTC-5" not in g.retiring
    assert cids and all(fx.o[x]["state"] == "cancel" for x in cids)
    assert all(any(c["st"] == "buy" for c in s.state["cells"]) for s in g.slots.values())   # 나머지는 계속


def test_cannot_delete_grid_holding_coin(fx):
    g = new_grid(fx, [G1, G2])
    r = Runner(g, fx)
    r.tick(); fx.move(1025); r.tick()
    errs = g.update_config({"coins": [G1]})
    assert errs and "BTC-2" in g.slots


def test_buy_filled_during_delete_revives_grid(fx):
    g7 = {**BTC, "tag": "7", "lower": 990}
    g = new_grid(fx, [G1, g7])
    r = Runner(g, fx)
    r.tick()
    assert g.update_config({"coins": [G1]}) == []
    s7 = g.retiring["BTC-7"][0]
    for c in s7.state["cells"]:
        if c["st"] == "buy":
            fx.o[c["cid"]]["state"] = "done"
            break
    g._retire(fx)
    assert "BTC-7" in g.slots
    assert "BTC-7" in [GB.slot_id(c) for c in g.cfg["coins"]]
