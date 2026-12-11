"""백테스트가 돌아가고 숫자가 앞뒤가 맞는지 (가짜 시세)"""
import math

from grid_backtest import run_grid_backtest
from grid_strategy import apply_range_mode


def candles(n=24 * 10):
    out = []
    for k in range(n):
        p = 1000 + 30 * math.sin(k / 6)
        out.append({"kst": f"2026-01-{1 + k // 24:02d} {k % 24:02d}:00", "o": p, "h": p + 8, "l": p - 8, "c": p + 1})
    return out


def test_grid_backtest_runs():
    cfg = {"range_mode": "gap", "lower": 960, "gap_pct": 1, "grids": 8, "upper": 0, "krw_per_grid": 100000,
           "fee_pct": 0.05, "stop_loss_enabled": False, "stop_loss_price": 0, "max_buy_orders": 0}
    r = run_grid_backtest(candles(), apply_range_mode(cfg, 0), 0)
    assert r["round_trips"] > 0 and r["realized"] > 0
    assert abs(r["total_pnl"] - r["realized"] - r["end_unrealized"]) <= 1
