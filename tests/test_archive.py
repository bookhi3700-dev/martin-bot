"""그리드·코인을 삭제해도 누적 실현손익 유지"""
import bot as BM
import grid_bot as GB
from conftest import BTC, MartinStub, new_grid


def test_grid_delete_keeps_total_realized(fx):
    g = new_grid(fx, [BTC, {**BTC, "tag": "6"}], running=False)
    g.slots["BTC"].state["stats"].update(realized=5000.0, round_trips=3, fees=100.0)
    g.slots["BTC"].save()
    g.slots["BTC-6"].state["stats"].update(realized=8000.0, round_trips=4, fees=150.0)
    assert g.update_config({"coins": [BTC]}) == []
    t = g.status()["total"]
    assert t["realized"] == 13000 and t["round_trips"] == 7
    assert g.update_config({"coins": [BTC, {**BTC, "tag": "6"}]}) == []               # 다시 추가 → 0부터
    assert g.slots["BTC-6"].state["stats"]["realized"] == 0
    assert g.status()["total"]["realized"] == 13000                                     # 두 번 안 더함
    assert GB.GridBot(MartinStub()).status()["total"]["realized"] == 13000             # 재시작 후에도


def test_martin_delete_keeps_total_realized():
    b = BM.Bot()
    cs = [dict(c) for c in b.cfg["coins"]]
    if len(cs) < 2:
        cs = cs + [{**cs[0], "coin": "XRP" if cs[0]["coin"] != "XRP" else "SOL"}]
        assert b.update_config({"coins": cs}) == []
    a, z = cs[0]["coin"], cs[1]["coin"]
    b.slots[a].stats.update(realized=3000, cycles=2)
    b.slots[z].stats.update(realized=7000, cycles=5)
    assert b.update_config({"coins": [c for c in cs if c["coin"] != z]}) == []
    t = b.status()["total"]
    assert t["realized"] == 10000 and t["cycles"] == 7
    assert b.update_config({"coins": cs}) == []
    assert b.status()["total"]["realized"] == 10000
