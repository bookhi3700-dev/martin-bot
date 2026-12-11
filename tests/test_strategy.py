"""격자 계산·오류 판별 같은 작은 함수들"""
import pytest

from grid_bot import is_krw_short
from grid_strategy import apply_range_mode, build_levels, extension_plan, resize_levels, removed_range


@pytest.mark.parametrize("msg,expected", [
    ("코인원 오류 103: lack of balance", True),
    ("업비트 오류 insufficient_funds_bid", True),
    ("잔고가 부족합니다", True),
    ("코인원 오류 107: parameter error", False),
])
def test_krw_short_detection(msg, expected):
    assert is_krw_short(Exception(msg)) == expected


def test_gap_levels_are_geometric():
    lv = build_levels(apply_range_mode({"range_mode": "gap", "lower": 1000, "gap_pct": 1, "grids": 3, "upper": 0}, 0), 0)
    assert len(lv) == 4 and lv[0] == 1000
    assert all(abs(b / a - 1.01) < 1e-9 for a, b in zip(lv, lv[1:]))


def test_extension_plan_add_and_remove():
    base = {"range_mode": "gap", "gap_pct": 1, "krw_per_grid": 100000, "lower": 1000, "grids": 5}
    assert extension_plan(base, {**base, "lower": 1000 / 1.01 ** 2, "grids": 8}) == (2, 1)
    assert extension_plan(base, {**base, "lower": 1000 * 1.01, "grids": 3}) == (-1, -1)
    assert isinstance(extension_plan(base, {**base, "lower": 995, "grids": 6}), str)    # 간격에 안 맞음
    assert extension_plan(base, {**base, "gap_pct": 2}) is None                         # 간격 변경은 해당 없음


def test_resize_levels_keeps_existing_prices():
    cur = [1000.0, 1010.0, 1020.1, 1030.3]
    out = resize_levels(cur, -1, 1, 1, 0)
    assert out[:3] == cur[1:] and len(out) == 4
    assert removed_range(3, -1, -1) == [0, 2]
