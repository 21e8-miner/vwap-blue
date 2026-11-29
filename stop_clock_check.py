#!/usr/bin/env python3
"""
stop_clock_check.py — the stop buffer on a variance clock, replayed paired with the engine's on the same bars.

Why: band_scaling_check.py found regular-hours equity returns are a random walk with a U-shaped volatility
curve. Both stops (the gap fade's blue ± atr_mult × ATR × adapt and the reclaim's extreme ± atr_mult × ATR)
use ATR14 of the last 5-minute bars, which lags that curve: at 09:35 its window is mostly quiet premarket bars,
at 10:30 it still carries the open's ranges, so the same trade gets a tight stop at the open and a loose one
an hour later. The variant measures the buffer in variance time instead.

Clock ATR at bar e (pre-registered, one variant, nothing tuned):
  * P[s]: the median true range as a share of the prior close for 5-minute slot s (pooled with slots s ± 1)
    over the prior sessions in the grade's own window (the replay hands the engine 8; at least 3 needed).
    True ranges inside a day only: a day's first bar uses high − low, so the overnight gap stays out.
  * L: today's level, Wilder ATR14 (the engine's recursion and 40-bar window) of TR_j / close_j-1 / P[s_j].
  * clock ATR = L × RMS(P over the next six slots, before 16:00) × close_e: the noise the trade will sit in
    over the next half hour at today's level. Without a profile (first sessions) it is the engine's ATR.
Only the two stop buffers read ATR (engine.py `st["atr"]`), so the variant changes stops, and through them
risk, R, grade and stop-outs, nothing else.

Harness as second_look_check.py: decision-time replay (next-bar fill + 2 bps, flat by 16:00, net of costs,
session-clustered), grade floor B so the fades are in; stats for all trades, reclaims (grade A) and fades, each
with the mirror control. The paired difference is taken on (ticker, session) pairs both arms traded.

  python3 stop_clock_check.py --bars data/backtests/alpaca_5m_2y.pkl --out research/stop_clock_check_<date>.json \
      --trades-out data/backtests/stop_clock_trades_<date>.json
"""

from __future__ import annotations

import argparse
import json
import math
import pickle
import statistics
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import engine  # noqa: E402
import honest  # noqa: E402
import replay_sessions as rs  # noqa: E402

SLOT_M = 5
POOL = 1                 # slots either side pooled into each slot's median
MIN_SESSIONS = 3
FWD_SLOTS = 6            # the next half hour
CLOSE_M = 960
PERIOD = 14
WINDOW = 40

_BASE_TRAIL = engine._atr_trail
_profiles: Dict[Any, Optional[Dict[int, float]]] = {}


def slot_profile(bars: List[Dict[str, Any]], day: str) -> Optional[Dict[int, float]]:
    """{slot: median TR / prior close} over the sessions before `day` in `bars`, slots pooled ± POOL; None if < MIN_SESSIONS."""
    vals: Dict[int, List[float]] = {}
    days = set()
    prev = None
    for b in bars:
        if b["d"] >= day:
            break
        if not b["hlReal"]:
            continue
        if prev is not None and prev["d"] == b["d"] and prev["c"]:
            tr = max(b["h"] - b["l"], abs(b["h"] - prev["c"]), abs(b["l"] - prev["c"])) / prev["c"]
        elif b["c"]:
            tr = (b["h"] - b["l"]) / b["c"]
        else:
            prev = b
            continue
        days.add(b["d"])
        vals.setdefault(b["mins"] // SLOT_M, []).append(tr)
        prev = b
    if len(days) < MIN_SESSIONS:
        return None
    out = {}
    for s in vals:
        pool = [v for k in range(s - POOL, s + POOL + 1) for v in vals.get(k, [])]
        med = statistics.median(pool)
        if med > 0:
            out[s] = med
    return out or None


def clock_atr(bars: List[Dict[str, Any]], end: int, prof: Dict[int, float]) -> Optional[float]:
    """L × RMS(P over the next FWD_SLOTS slots) × close, L the Wilder ATR14 of TR / prior close / P[slot] (see the docstring)."""
    zs = []
    prev = None
    for i in range(max(0, end - WINDOW), end + 1):
        b = bars[i]
        if not b["hlReal"]:
            continue
        p = prof.get(b["mins"] // SLOT_M)
        if prev is not None and prev["d"] == b["d"] and prev["c"]:
            tr = max(b["h"] - b["l"], abs(b["h"] - prev["c"]), abs(b["l"] - prev["c"])) / prev["c"]
        else:
            tr = (b["h"] - b["l"]) / b["c"] if b["c"] else None
        prev = b
        if tr is not None and p:
            zs.append(tr / p)
    if len(zs) < PERIOD:
        return None
    lvl = sum(zs[:PERIOD]) / PERIOD
    for z in zs[PERIOD:]:
        lvl = (lvl * (PERIOD - 1) + z) / PERIOD
    s0 = bars[end]["mins"] // SLOT_M
    fwd = [prof[s] for s in range(s0 + 1, s0 + 1 + FWD_SLOTS) if s * SLOT_M < CLOSE_M and s in prof]
    if not fwd:
        fwd = [prof[s0]] if s0 in prof else []
    if not fwd:
        return None
    return lvl * math.sqrt(sum(p * p for p in fwd) / len(fwd)) * bars[end]["c"]


def clock_trail(bars: List[Dict[str, Any]], i0: int, iN: int, period: int = 14) -> List[Optional[float]]:
    """Drop-in for engine._atr_trail: the clock ATR where a profile exists, the engine's ATR where it does not."""
    base = _BASE_TRAIL(bars, i0, iN, period)
    out = []
    for k, end in enumerate(range(i0, iN + 1)):
        day = bars[end]["d"]
        key = (bars[0]["ts"], day)
        if key not in _profiles:
            if len(_profiles) > 4096:
                _profiles.clear()
            _profiles[key] = slot_profile(bars, day)
        prof = _profiles[key]
        c = clock_atr(bars, end, prof) if prof else None
        out.append(c if c is not None else base[k])
    return out


def atr_ratio_by_time(bars: Dict[str, Any], names: List[str], sessions: int = 60) -> Dict[str, Any]:
    """Median clock ATR / engine ATR by half hour of the regular session, on the last `sessions` of a few names
    (each bar graded on the 8 sessions before it, as the replay does): the check that the clock does what it says."""
    by: Dict[str, List[float]] = {}
    for t in names:
        if t not in bars:
            continue
        parsed = engine._prep_bars(bars[t])
        first: Dict[str, int] = {}
        for i, b in enumerate(parsed):
            first.setdefault(b["d"], i)
        days = list(first)
        for j in range(max(rs.LOOKBACK_SESSIONS, len(days) - sessions), len(days)):
            lo = first[days[j - rs.LOOKBACK_SESSIONS]]
            hi = first[days[j + 1]] if j + 1 < len(days) else len(parsed)
            window = parsed[lo:hi]
            i0 = first[days[j]] - lo
            prof = slot_profile(window, days[j])
            if not prof:
                continue
            base = _BASE_TRAIL(window, i0, len(window) - 1)
            for k, end in enumerate(range(i0, len(window))):
                m = window[end]["mins"]
                if not (570 <= m < CLOSE_M) or not base[k]:
                    continue
                c = clock_atr(window, end, prof)
                if c:
                    h = f"{(m // 30) * 30 // 60:02d}:{(m // 30) * 30 % 60:02d}"
                    by.setdefault(h, []).append(c / base[k])
    return {h: {"n": len(v), "median": round(statistics.median(v), 3)} for h, v in sorted(by.items())}


def _init(variant: str) -> None:
    engine._atr_trail = clock_trail if variant == "clock" else _BASE_TRAIL


def _part(job):
    return rs._replay_part(job)


def trim(cache: Dict[str, Any], tickers: List[str], start: Optional[str]) -> Dict[str, Any]:
    bars = {}
    for t in tickers:
        df = cache["bars"].get(t)
        if df is None or df.empty:
            continue
        bars[t] = df[df.index >= start] if start else df
    return bars


def run(bars, cache, variant: str, jobs: int) -> List[Dict[str, Any]]:
    tickers = list(bars)
    parts = [p for p in (tickers[i::jobs] for i in range(jobs)) if p]
    daily = cache.get("daily") or {}
    work = [(p, {t: bars[t] for t in p}, {t: daily[t] for t in p if t in daily}, cache.get("bar_prov") or {},
             cache.get("qmeta") or {}, "B", "next_open", 2.0) for p in parts]
    trades = []
    with ProcessPoolExecutor(len(work), initializer=_init, initargs=(variant,)) as ex:
        for tr, _sk in ex.map(_part, work):
            trades += [asdict(t) for t in tr if t.model == "classic"]
    return trades


def stat(sel: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not sel:
        return None
    s = honest.clustered([t["r_net"] for t in sel], [t["session"] for t in sel])
    m = honest.clustered([t["mirror_r_net"] for t in sel if t.get("mirror_r_net") is not None],
                         [t["session"] for t in sel if t.get("mirror_r_net") is not None])
    pct = honest.clustered([t["pnl_pct_net"] for t in sel], [t["session"] for t in sel])
    gross = honest.clustered([t["r_net"] + honest.cost_r(t["ticker"], t["entry"], t["stop"]) for t in sel], [t["session"] for t in sel])
    return {"n": s["n"], "sessions": s["clusters"], "mean": s["mean"], "se": s["se"], "t": s["t"], "verdict": honest.verdict(s),
            "mirror": m["mean"], "mirror_se": m["se"], "pnl_pct": pct["mean"], "pnl_pct_se": pct["se"],
            "gross_mean": gross["mean"], "gross_se": gross["se"],
            "stop": sum(t["exit_reason"] == "stop" for t in sel), "target": sum(t["exit_reason"] == "target" for t in sel),
            "risk_pct_median": round(statistics.median(abs(t["entry"] - t["stop"]) / t["entry"] * 100 for t in sel), 3)}


def summary(trades: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {"all": stat(trades), "mdrev": stat([t for t in trades if t["setup_mode"] == "mdrev"]),
            "fades": stat([t for t in trades if t["setup_mode"] != "mdrev"]),
            "first_hour": stat([t for t in trades if t["trigger_time"][-5:] < "10:30"]),
            "after_first_hour": stat([t for t in trades if t["trigger_time"][-5:] >= "10:30"])}


def paired(base: List[Dict[str, Any]], var: List[Dict[str, Any]]) -> Dict[str, Any]:
    """clock − base on the (ticker, session) first trades both arms took; risk ratio is the buffer's effect on the stop."""
    a = {(t["ticker"], t["session"]): t for t in base if t.get("nth", 1) == 1}
    b = {(t["ticker"], t["session"]): t for t in var if t.get("nth", 1) == 1}
    keys = sorted(set(a) & set(b))
    only_a, only_b = set(a) - set(b), set(b) - set(a)
    out = {"pairs": len(keys), "base_only": len(only_a), "clock_only": len(only_b),
           # trades one arm took and the other did not: a few have stops cents wide and R in the hundreds
           "base_only_r_sum": round(sum(a[k]["r_net"] for k in only_a), 1), "clock_only_r_sum": round(sum(b[k]["r_net"] for k in only_b), 1)}
    for label, pick in (("all", lambda t: True), ("mdrev", lambda t: t["setup_mode"] == "mdrev"),
                        ("fades", lambda t: t["setup_mode"] != "mdrev"),
                        ("first_hour", lambda t: t["trigger_time"][-5:] < "10:30"),
                        ("after_first_hour", lambda t: t["trigger_time"][-5:] >= "10:30")):
        ks = [k for k in keys if pick(a[k])]
        if not ks:
            continue
        d_pct = honest.clustered([b[k]["pnl_pct_net"] - a[k]["pnl_pct_net"] for k in ks], [k[1] for k in ks])
        d_r = honest.clustered([b[k]["r_net"] - a[k]["r_net"] for k in ks], [k[1] for k in ks])
        ratio = [abs(b[k]["entry"] - b[k]["stop"]) / abs(a[k]["entry"] - a[k]["stop"]) for k in ks if a[k]["entry"] != a[k]["stop"]]
        out[label] = {"n": len(ks), "pnl_pct_diff": d_pct, "r_net_diff": d_r,
                      "risk_ratio_q10_50_90": [round(statistics.quantiles(ratio, n=10)[0], 3), round(statistics.median(ratio), 3),
                                               round(statistics.quantiles(ratio, n=10)[-1], 3)] if len(ratio) >= 10 else None}
    return out


def fmt(s: Optional[Dict[str, Any]]) -> str:
    if not s:
        return "n=0"
    return (f"n {s['n']:5d} ({s['sessions']} sess) {s['mean']:+.3f}R ± {s['se']:.3f} (t {s['t']:+.1f})  gross {s['gross_mean']:+.3f}  mirror {s['mirror']:+.3f}"
            f"  {s['pnl_pct']:+.3f}%  stop {s['stop']} target {s['target']}  risk~{s['risk_pct_median']}%")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bars", required=True)
    ap.add_argument("--max-tickers", type=int, default=96, help="the replay's universe (load_universe), as the banner replays")
    ap.add_argument("--start", help="first bar to keep, YYYY-MM-DD (default: all)")
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--out", help="summary JSON (research/)")
    ap.add_argument("--trades-out", help="every trade of both arms (large; keep under data/backtests/, git-ignored)")
    a = ap.parse_args()
    t0 = time.time()
    cache = pickle.loads(Path(a.bars).read_bytes())
    uni = rs.load_universe(max_n=a.max_tickers)
    for t in ["SPY", "QQQ", "IWM", "NVDA", "AAPL", "MSFT", "AMD", "TSLA", "META"]:
        if t not in uni:
            uni.append(t)
    tickers = [t for t in dict.fromkeys(uni) if t in cache["bars"]][: a.max_tickers]
    bars = trim(cache, tickers, a.start)
    print(f"{len(bars)} tickers · bars {a.bars} (fetched {cache.get('fetched_at')}) · start {a.start or 'all'}", flush=True)
    res: Dict[str, Any] = {"method": __doc__, "bars": a.bars, "tickers": list(bars), "start": a.start,
                           "params": {"slot_m": SLOT_M, "pool": POOL, "min_sessions": MIN_SESSIONS, "fwd_slots": FWD_SLOTS}}
    res["clock_over_engine_atr_by_half_hour"] = atr_ratio_by_time(bars, ["SPY", "QQQ", "NVDA", "AAPL", "TSLA", "AMD"])
    print("clock ATR / engine ATR, median by half hour:", {h: v["median"] for h, v in res["clock_over_engine_atr_by_half_hour"].items()}, flush=True)
    arms = {}
    for variant in ("base", "clock"):
        tr = run(bars, cache, variant, a.jobs)
        arms[variant] = tr
        res[variant] = summary(tr)
        print(f"[{time.time() - t0:6.0f}s] {variant}", flush=True)
        for part, s in res[variant].items():
            print(f"  {part:16s} {fmt(s)}", flush=True)
    sessions = sorted({t["session"] for t in arms["base"]})
    res["window"] = [sessions[0], sessions[-1]] if sessions else None
    res["paired"] = paired(arms["base"], arms["clock"])
    print("paired (clock − base, same ticker-session):", json.dumps(res["paired"], default=str)[:1200])
    if a.out:
        Path(a.out).write_text(json.dumps(res, indent=1, default=str))
        print(f"wrote {a.out}")
    if a.trades_out:
        trades = {k: [{f: t[f] for f in ("ticker", "session", "setup_mode", "side", "entry", "stop", "target", "r_net",
                                                 "pnl_pct_net", "mirror_r_net", "exit_reason", "trigger_time", "nth")} for t in v]
                  for k, v in arms.items()}
        Path(a.trades_out).write_text(json.dumps(trades))
        print(f"wrote {a.trades_out}")
    print(f"done in {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
