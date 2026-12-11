"""Grid 기본 매매: 매수 → 매도 → 다시 매수, 재시작 후 이어서"""
import grid_bot as GB
from conftest import BTC, Runner, new_grid, MartinStub


def states(s):
    return [c["st"] for c in s.state["cells"]]


def test_buy_then_sell_round_trip(fx):
    g = new_grid(fx, [BTC])
    r = Runner(g, fx)
    s = g.slots["BTC"]
    r.tick()
    assert "buy" in states(s)                       # 현재가 아래 칸에 매수 대기
    fx.move(1025); r.tick()                         # 1030 칸 매수 체결
    assert "sell" in states(s)                      # → 바로 위에 매도 대기
    fx.move(1045); r.tick()                         # 매도 체결
    assert s.state["stats"]["round_trips"] == 1
    assert s.state["stats"]["realized"] > 0
    assert "sell" not in states(s)


def test_restart_keeps_cells_and_orders(fx):
    g = new_grid(fx, [BTC])
    r = Runner(g, fx)
    r.tick(); fx.move(1025); r.tick()
    before = [(c["st"], c["cid"]) for c in g.slots["BTC"].state["cells"]]
    g2 = GB.GridBot(MartinStub())                   # 서버 재시작 흉내
    after = [(c["st"], c["cid"]) for c in g2.slots["BTC"].state["cells"]]
    assert after == before


def test_max_buy_orders_limits_resting_buys(fx):
    g = new_grid(fx, [{**BTC, "grids": 10, "max_buy_orders": 1}])
    fx.move(1080)
    Runner(g, fx).tick()
    assert states(g.slots["BTC"]).count("buy") == 1
