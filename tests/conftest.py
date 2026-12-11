"""테스트 공통 준비.

- 실제 거래소·텔레그램에는 절대 연결하지 않습니다 (가짜 거래소 + 네트워크 차단).
- 설정·상태 파일은 테스트마다 새 임시 폴더에 씁니다 (서버의 data 폴더·설정 파일은 건드리지 않음).

실행: 저장소 폴더에서  python -m pytest -q
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bot as BM            # noqa: E402
import exchanges as X       # noqa: E402
import grid_bot as GB       # noqa: E402


class FakeExchange:
    """지정가 주문만 흉내 내는 가짜 거래소. move(가격)로 시세를 움직이면 닿은 주문이 체결됩니다."""
    name = "가짜"

    def __init__(self, price=1035.0, tick=0.1):
        self.p = {"KRW-BTC": price}
        self.tick = tick
        self.o = {}

    def prices(self, ms):
        return {m: self.p[m] for m in ms}

    def price(self, m):
        return self.p[m]

    def market_info(self, m):
        return {"tick": self.tick, "qty_step": 1e-8, "min_krw": 5000.0}

    def move(self, p):
        lo, hi = min(self.p["KRW-BTC"], p), max(self.p["KRW-BTC"], p)
        self.p["KRW-BTC"] = p
        for o in self.o.values():
            if o["state"] != "open":
                continue
            if (o["side"] == "bid" and lo <= o["price"]) or (o["side"] == "ask" and hi >= o["price"]):
                o["state"] = "done"

    def limit_order(self, m, side, price, qty, cid, tick=1, qs=1e-8):
        self.o[cid] = dict(side=side, price=price, qty=qty, state="open")
        return cid

    def get_order(self, cid, m):
        o = self.o.get(cid)
        if not o:
            raise X.OrderNotFound("no")
        q = o["qty"] if o["state"] == "done" else 0
        return {"state": o["state"], "qty": q, "avg": o["price"], "funds": q * o["price"],
                "fee": q * o["price"] * .002, "fee_coin": False, "remain": 0}

    def cancel_order(self, cid, m):
        o = self.o.get(cid)
        if o and o["state"] == "open":
            o["state"] = "cancel"

    def market_sell(self, m, v):
        return {"volume": v, "krw": v * self.p[m], "price": self.p[m], "fee": 0}


class MartinStub:
    """GridBot이 참조하는 Martin 봇 자리 (설정만 있으면 됨)"""
    cfg = {"mode": "paper", "exchange": "upbit", "coins": [], "access_key": "", "secret_key": ""}


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    """모든 테스트: 파일은 임시 폴더로, 네트워크는 차단"""
    d = str(tmp_path)
    monkeypatch.setattr(GB, "DATA_DIR", d)
    monkeypatch.setattr(GB, "CONFIG_PATH", os.path.join(d, "grid_config.json"))
    monkeypatch.setattr(GB, "RUN_FLAG", os.path.join(d, "grid_running.flag"))
    monkeypatch.setattr(BM, "DATA_DIR", d)
    monkeypatch.setattr(BM, "CONFIG_PATH", os.path.join(d, "config.json"))
    monkeypatch.setattr(BM.Bot, "RUN_FLAG", os.path.join(d, "running.flag"))
    monkeypatch.setattr(X, "MIN_GAP_SEC", 0)

    def no_network(*a, **k):
        raise RuntimeError("테스트 중에는 네트워크를 쓰지 않습니다")
    import requests
    monkeypatch.setattr(requests, "get", no_network)
    monkeypatch.setattr(requests, "post", no_network)
    return d


@pytest.fixture
def fx(monkeypatch):
    f = FakeExchange()
    monkeypatch.setattr(GB, "exchange_class", lambda name: (lambda *a: f))
    return f


def new_grid(fx, coins, running=True, **glob):
    """가짜 거래소에 붙은 GridBot (실전 모드 흉내, 실제 연결 없음)"""
    g = GB.GridBot(MartinStub())
    errs = g.update_config({"exchange": "coinone", "mode": "live", "access_key": "k", "secret_key": "s",
                            "fee_pct": 0.2, **glob, "coins": coins})
    assert errs == [], errs
    g.make_exchange = lambda: fx
    g.running = running
    return g


class Runner:
    """실행 루프 대신 한 번씩 손으로 돌리는 도우미"""

    def __init__(self, g, fx):
        self.g, self.fx = g, fx
        self.mi = {}

    def prep(self):
        for sid, s in self.g.slots.items():
            if sid not in self.mi or s.reprep:
                s.reprep = False
                self.mi[sid] = s.prepare(self.fx)

    def tick(self, n=2):
        for _ in range(n):
            self.g._retire(self.fx)
            self.prep()
            for sid, s in list(self.g.slots.items()):
                s.tick(self.fx, self.fx.p["KRW-BTC"], self.mi[sid])


BTC = {"coin": "BTC", "range_mode": "gap", "lower": 1000, "gap_pct": 1, "grids": 5,
       "krw_per_grid": 100000, "max_buy_orders": 0}
