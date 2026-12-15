"""안전장치: 주문 전송 중 거래소 서버 오류 → '확인 필요', Grid 작업이 죽으면 멈춤 표시"""
import time

import pytest
import requests

import exchanges as X
from conftest import BTC, Runner, new_grid


class Resp:
    def __init__(self, code, body=None, text=""):
        self.status_code, self._b, self.text = code, body, text

    def json(self):
        if self._b is None:
            raise ValueError("not json")
        return self._b


def test_server_error_classification():
    up = X.Upbit("a", "b" * 32)
    with pytest.raises(X.ServerError):
        up._check(Resp(502, text="<html>Bad Gateway</html>"))
    with pytest.raises(X.ServerError):
        up._check(Resp(500, {"error": {"name": "server_error"}}))
    with pytest.raises(X.ExchangeError) as e:              # 4xx 는 '확실히 거절' → 일반 오류
        up._check(Resp(400, {"error": {"name": "insufficient_funds_bid"}}))
    assert not isinstance(e.value, X.ServerError)


@pytest.mark.parametrize("cls", [X.Upbit, X.Bithumb, X.Coinone])
def test_limit_order_5xx_is_unconfirmed(cls, monkeypatch):
    ex = cls("a", "b" * 32)
    monkeypatch.setattr(requests, "post", lambda *a, **k: Resp(504, text="<html>Gateway Timeout</html>"))
    with pytest.raises(X.OrderUnconfirmed):
        ex.limit_order("KRW-BTC", "bid", 1000, 0.1, "grd-x", 1, 1e-8)


def test_grid_keeps_cid_when_unconfirmed(fx):
    """서버 오류로 접수 확인이 안 되면 칸을 비우지 않고 주문 ID를 남겨 다음에 조회 → 실제로 들어갔으면 그대로 이어감"""
    g = new_grid(fx, [BTC])
    r = Runner(g, fx)
    real = fx.limit_order

    def flaky(*a):
        real(*a)                                       # 주문은 실제로 들어갔지만
        raise X.OrderUnconfirmed("504")                # 응답은 서버 오류
    fx.limit_order = flaky
    r.tick(n=1)
    s = g.slots["BTC"]
    pending = [c for c in s.state["cells"] if c["st"] == "buy"]
    assert pending and all(not c["ok"] and c["cid"] for c in pending)
    fx.limit_order = real
    n_orders = len(fx.o)
    r.tick(n=1)
    assert all(c["ok"] for c in s.state["cells"] if c["st"] == "buy")
    assert len(fx.o) == n_orders                       # 같은 칸에 주문을 또 내지 않음


def test_loop_crash_marks_stopped_and_notifies(fx, monkeypatch):
    g = new_grid(fx, [BTC], running=False)
    sent = []
    monkeypatch.setattr(g, "_telegram", lambda m: sent.append(m))
    monkeypatch.setattr(g, "_retire", lambda ex: (_ for _ in ()).throw(OSError("disk full")))
    assert g.start() == []
    g.thread.join(timeout=5)
    st = g.status()
    assert not st["running"] and "disk full" in st["crashed"]
    assert any("예기치 않게 멈췄" in m for m in sent)
    assert fx.o == {} or all(o["state"] == "open" for o in fx.o.values())   # 주문은 취소하지 않음


def test_dead_thread_detected_by_status(fx):
    g = new_grid(fx, [BTC], running=True)

    class Dead:
        def is_alive(self):
            return False
    g.thread = Dead()
    st = g.status()
    assert not st["running"] and st["crashed"]


def test_krw_short_message_names_grid_cell(fx):
    """잔고 부족 알림에 어느 그리드의 몇 칸 매수가 실패했는지 표시"""
    def short(*a, **k):
        raise X.ExchangeError("원화 잔고 부족: 필요 100,000원 / 사용 가능 0원")
    fx.limit_order = short
    g = new_grid(fx, [{**BTC, "tag": "2"}])
    Runner(g, fx).tick(1)
    msgs = [m for m in g.logs if "잔고 부족" in m]
    assert msgs and "BTC-2 " in msgs[0] and "칸 매수 실패" in msgs[0]


def test_martin_krw_short_message_names_step(monkeypatch):
    import bot as BM
    b = BM.Bot()
    sent = []
    monkeypatch.setattr(b, "log", lambda msg, notify=False: sent.append(msg))

    class Ex:
        def market_buy(self, m, krw):
            raise X.ExchangeError("원화 잔고 부족: 필요 5,000원 / 사용 가능 0원")
    slot = BM.Slot(b, "BTC")
    b.slots["BTC"] = slot
    monkeypatch.setattr(b, "coin_cfg", lambda c: {**BM.GLOBAL_DEFAULTS, **BM.COIN_DEFAULTS, "coin_budget": 0,
                                                    "start_price": 0, "auto_restart": True})
    b.cfg["total_budget"] = 0
    b._tick_coin(Ex(), slot, 1000.0)
    b._tick_coin(Ex(), slot, 1000.0)          # 10분 안에는 다시 알리지 않음
    assert len(sent) == 1 and "BTC 1단계 매수 실패(원화 잔고 부족)" in sent[0]
