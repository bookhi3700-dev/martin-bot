"""월별·일별 실현손익 집계 — 대시보드의 월별 막대그래프, 텔레그램 일일 요약용.

각 코인/그리드의 stats["monthly"] = {"YYYY-MM": 원} 에 실현손익이 날 때마다 더합니다.
매매 기록(history)은 최근 200~300건만 남기 때문에, 오래 돌려도 월별 합계가 사라지지 않도록 따로 저장합니다.
stats["daily"] = {"YYYY-MM-DD": {"p": 실현손익, "s": 매도 체결 수, "b": 매수 체결 수}} 는 최근 DAILY_KEEP일만 남깁니다.
"""
import csv
import os
from datetime import datetime


def month_of(ts=None):
    """'2026-12-08 13:05:00' → '2026-12' (없으면 지금)"""
    return str(ts)[:7] if ts else datetime.now().strftime("%Y-%m")


DAILY_KEEP = 40


def day_of(ts=None):
    """'2026-12-08 13:05:00' → '2026-12-08' (없으면 오늘)"""
    return str(ts)[:10] if ts else datetime.now().strftime("%Y-%m-%d")


def _day(stats, ts=None):
    d = stats.setdefault("daily", {})
    e = d.setdefault(day_of(ts), {"p": 0, "s": 0, "b": 0})
    if len(d) > DAILY_KEEP:
        for old in sorted(d)[:-DAILY_KEEP]:
            del d[old]
    return e


def add(stats, profit, ts=None):
    """매도 체결(실현손익) 1건 — 월별 합계와 일별 합계·횟수에 더함"""
    m = stats.setdefault("monthly", {})
    k = month_of(ts)
    m[k] = round(m.get(k, 0) + profit, 2)
    e = _day(stats, ts)
    e["p"] = round(e.get("p", 0) + profit, 2)
    e["s"] = e.get("s", 0) + 1


def add_buy(stats, ts=None):
    """매수 체결 1건 — 일별 횟수만"""
    e = _day(stats, ts)
    e["b"] = e.get("b", 0) + 1


def day_total(day, *stats_list):
    """여러 코인/그리드의 같은 날 합계 {"p", "s", "b"}"""
    out = {"p": 0, "s": 0, "b": 0}
    for st in stats_list:
        e = ((st or {}).get("daily") or {}).get(day) or {}
        for k in out:
            out[k] += e.get(k, 0)
    out["p"] = round(out["p"], 2)
    return out


def daily_from_history(history, key):
    """예전 버전 상태 파일에는 daily가 없으므로 남아 있는 매매 기록(매도)으로 최근 날짜만 채움"""
    out = {}
    for h in history or []:
        ts = h.get(key)
        if ts and h.get("profit") is not None:
            e = out.setdefault(day_of(ts), {"p": 0, "s": 0, "b": 0})
            e["p"] = round(e["p"] + h["profit"], 2)
            e["s"] += 1
    return {k: out[k] for k in sorted(out)[-DAILY_KEEP:]}


def merge(*dicts):
    out = {}
    for d in dicts:
        for k, v in (d or {}).items():
            out[k] = round(out.get(k, 0) + v, 2)
    return out


def from_history(history, key):
    """예전 버전 상태 파일에는 monthly가 없으므로 남아 있는 매매 기록으로 채움.
    기록에서 빠진 오래된 손익은 월을 알 수 없으므로 넣지 않음 (그래프에서는 '이전 기록'으로 누적선의 출발점이 됨)."""
    out = {}
    for h in history or []:
        ts = h.get(key)
        if ts and h.get("profit") is not None:
            k = month_of(ts)
            out[k] = round(out.get(k, 0) + h["profit"], 2)
    return out


def from_grid_csv(path, realized):
    """그리드 체결 CSV(손익 열)로 월별 합계를 만듦. 합계가 누적 실현손익과 맞을 때만 사용 (아니면 None)."""
    if not os.path.exists(path):
        return None
    out = {}
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                p = (row.get("손익") or "").strip()
                if p and row.get("시각"):
                    k = month_of(row["시각"])
                    out[k] = out.get(k, 0) + float(p)
    except (OSError, ValueError):
        return None
    total = sum(out.values())
    # CSV는 원 단위로 반올림해 적으므로 건수만큼의 오차는 허용
    if abs(total - realized) > max(1000, abs(realized) * 0.01):
        return None
    return {k: round(v, 2) for k, v in out.items()}
