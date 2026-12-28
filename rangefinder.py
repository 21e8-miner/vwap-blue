"""
Hit the Bid feed on the desk: a pasted alert feed, read next to blue and orange.

You select the alert feed on rangefinder.stockmarketmedia.com, copy, and paste it into the desk. Nothing here
opens that site: its terms (https://www.stockmarketmedia.com/terms, sections 6 and 7) bar scraping and data
mining, and limit copies to personal, non-commercial use. So there is no fetcher, the alerts stay in
data/rangefinder/ (gitignored). The public page has a filter for a feed each visitor pastes (rangefinder.js, a
port of this parser) and ships no alerts. A feed the publisher permits (an API, or alert e-mails) can post the same text to /api/rangefinder/paste.

  parse(text)      alerts in page order, from the text a browser puts on the clipboard
  ingest(text)     parse, drop what is already stored, append the rest with the desk's reading at that moment
  trades(alerts)   OPEN / COMMENT / TRIM / CLOSE threaded into trades, per stock or option contract
  names(alerts)    what the scan should also grade: today's alerts and trades with no CLOSE pasted

The alerts change no grade, edge, rank or ledger entry. Whether they add anything has not been measured.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
STORE = Path(__file__).resolve().parent / "data" / "rangefinder" / "alerts.jsonl"
MAX_NAMES = 40
_lock = threading.Lock()

STAMP = re.compile(r"^(\d{1,2}/\d{1,2}/\d{4})\s*\|\s*(\d{1,2}:\d{2}\s*[AP]M)(?:\s*@\s*\$?([\d,]*\.?\d+))?$", re.I)
KIND = re.compile(r"^[A-Z][A-Z ]{1,19}$", re.I)      # the page draws labels in capitals; some copies keep "Close"
SYMBOL = re.compile(r"^[A-Z][A-Z0-9]{0,5}(?:[.\-][A-Z]{1,4})?$")
CONTRACT = re.compile(r"^\$(\d+(?:\.\d+)?)([CP])\s+exp\s+(\d{1,2}[A-Za-z]{3}\d{2})$")
LEVEL = re.compile(r"^(Target|Stop)\s+\$?([\d,]*\.?\d+)$", re.I)
QUOTE_LABELS = ("Day", "Since open", "Result")
NOISE = re.compile(r"^(?:(?:advance|decline)?\s*changeValue%?|[+-]?[\d.,]+\s*%)$", re.I)
SAYS_SIDE = re.compile(r"\b(?:going|been|we're|we are|i'm|i am)\s+(long|short)\b", re.I)
READING = ("price", "blue", "orange", "dist_std", "side", "grade", "signal", "state", "session_label",
           "stale_bars", "error")


SAYS_BUY = re.compile(r"\bbuy(?:ing)? it\b", re.I)


def _num(s: Optional[str]) -> Optional[float]:
    return float(s.replace(",", "")) if s else None


def _when(day: str, clock: str) -> str:
    return datetime.strptime(f"{day} {clock.upper().replace(' ', '')}", "%m/%d/%Y %I:%M%p").strftime("%Y-%m-%d %H:%M")


def _carousel_sides(lines: List[str]) -> Dict[tuple, str]:
    """The Today's Tickers cards state LONG or SHORT, which the chronological cards leave to their text."""
    out: Dict[tuple, str] = {}
    for i in range(len(lines) - 3):
        if lines[i].upper() in ("LONG", "SHORT"):
            try:
                out[(_when(lines[i + 2], lines[i + 1]), lines[i + 3])] = lines[i].lower()
            except ValueError:
                continue
    return out


def _card(kind: str, stamp: "re.Match[str]", body: List[str], sides: Dict[tuple, str]) -> Dict[str, Any]:
    a: Dict[str, Any] = {"kind": kind, "at": _when(stamp[1], stamp[2]), "price": _num(stamp[3]), "ticker": None,
                         "name": None, "contract": None, "side": None, "target": None, "stop": None,
                         "pattern": None, "text": ""}
    quote = next((i for i, s in enumerate(body) if s in QUOTE_LABELS), None)
    if quote is not None:
        for i in range(quote - 1, -1, -1):
            if SYMBOL.match(body[i]) and body[i] != "OPTION":
                a["ticker"] = body[i]
                for s in body[i + 1:quote]:
                    if CONTRACT.match(s):
                        a["contract"] = s
                    elif s != "OPTION" and not NOISE.match(s) and not a["name"]:
                        a["name"] = s
                body = body[:i]
                break
    words = []
    for s in body:
        lv = LEVEL.match(s)
        if lv:
            a[lv[1].lower()] = _num(lv[2])
        elif not NOISE.match(s):
            words.append(s)
    if a["ticker"] is None:
        words = words[:1]            # a general comment; whatever follows the last card is page furniture
    elif len(words) > 1 and len(words[0]) <= 40 and words[0][-1] not in ".!?…":
        a["pattern"] = words.pop(0)
    a["text"] = " ".join(words)
    if a["ticker"] and not a["contract"]:
        said = SAYS_SIDE.search(a["text"]) if kind == "OPEN" else None
        a["side"] = sides.get((a["at"], a["ticker"])) or (said[1].lower() if said else None)
        if not a["side"] and kind == "OPEN" and SAYS_BUY.search(a["text"]):
            a["side"] = "long"
    return a


def parse(text: str) -> Dict[str, Any]:
    """{"alerts": page order (newest first), "unread": cards whose ticker could not be read}"""
    lines = [s for s in (raw.replace("\u00a0", " ").strip() for raw in (text or "").splitlines()) if s]
    sides = _carousel_sides(lines)
    starts = [i for i in range(1, len(lines)) if STAMP.match(lines[i]) and KIND.match(lines[i - 1])]
    alerts, unread = [], 0
    for n, i in enumerate(starts):
        end = starts[n + 1] - 1 if n + 1 < len(starts) else len(lines)
        try:
            a = _card(lines[i - 1].upper(), STAMP.match(lines[i]), lines[i + 1:end], sides)
        except ValueError:           # an impossible date or time
            unread += 1
            continue
        if a["ticker"] is None and a["kind"] != "COMMENT":
            unread += 1              # e.g. the copy ended inside the card
            continue
        digest = hashlib.sha1(a["text"].encode()).hexdigest()[:10]
        a["key"] = "|".join(str(x or "") for x in (a["at"], a["kind"], a["ticker"], a["contract"], a["price"], digest))
        alerts.append(a)
    return {"alerts": alerts, "unread": unread}


def load(path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Every stored alert, oldest first. A damaged file raises: rewriting over it would lose the record."""
    p = path or STORE
    if not p.exists():
        return []
    rows = [json.loads(s) for s in p.read_text(encoding="utf-8").splitlines() if s.strip()]
    return sorted(rows, key=lambda a: a["at"])       # stable: one minute's alerts keep the order they came in


def reading(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    return {k: row.get(k) for k in READING if row.get(k) is not None} if row else None


def ingest(text: str, now: Optional[datetime] = None, row_for: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
           path: Optional[Path] = None) -> Dict[str, int]:
    """
    Store what is new. A same-day alert also keeps the desk's row for that ticker as it stood at the paste
    (`desk`, stamped `pasted_at`): that is when the desk saw it, not when the alert went out.
    """
    p, now = path or STORE, now or datetime.now(ET)
    got = parse(text)
    with _lock:
        rows = load(p)
        known = {a["key"]: a for a in rows}
        new, changed = 0, False
        for a in reversed(got["alerts"]):            # the page is newest first
            old = known.get(a["key"])
            if old:
                if a["side"] and not old.get("side"):
                    old["side"], changed = a["side"], True
                continue
            a["pasted_at"] = now.isoformat(timespec="seconds")
            today = a["at"][:10] == now.strftime("%Y-%m-%d")
            a["desk"] = reading(row_for(a["ticker"])) if row_for and today and a["ticker"] else None
            known[a["key"]] = a
            rows.append(a)
            new += 1
        if new or changed:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_text("".join(json.dumps(a, ensure_ascii=False) + "\n" for a in rows), encoding="utf-8")
            os.replace(tmp, p)
    return {"read": len(got["alerts"]), "new": new, "unread": got["unread"]}


def _move(t: Dict[str, Any], price: Optional[float]) -> Optional[float]:
    """% from the quoted open to `price` in the trade's direction; for a contract, the change in its premium."""
    if not t["entry"] or price is None or not (t["side"] or t["contract"]):
        return None
    return round((-1 if t["side"] == "short" else 1) * (price / t["entry"] - 1) * 100, 2)


def trades(alerts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Threads, latest first. The feed gives no sizes, so legs are listed and never averaged into one result.
    A TRIM or CLOSE with no OPEN pasted starts a thread with no entry.
    """
    live: Dict[tuple, Dict[str, Any]] = {}
    out: List[Dict[str, Any]] = []
    for a in alerts:
        if not a["ticker"] or a["kind"] == "WATCH":
            continue
        k = (a["ticker"], a["contract"])
        t = live.get(k)
        if a["kind"] == "OPEN" or (t is None and a["kind"] in ("TRIM", "CLOSE")):
            t = live[k] = {"ticker": a["ticker"], "contract": a["contract"], "side": None, "entry": None,
                           "opened": None, "stop": None, "target": None, "legs": [], "closed": None}
            out.append(t)
            if a["kind"] == "OPEN":
                t["entry"], t["opened"] = a["price"], a["at"]
        if t is None:
            continue
        t["side"] = t["side"] or a.get("side")
        for lv in ("stop", "target"):
            if a[lv] is not None:
                t[lv] = a[lv]
        t["last_at"], t["text"] = a["at"], a["text"]
        if a["kind"] in ("TRIM", "CLOSE"):
            t["legs"].append({"kind": a["kind"], "at": a["at"], "price": a["price"]})
        if a["kind"] == "CLOSE":
            t["closed"] = a["at"]
            live.pop(k)
    for t in out:
        for leg in t["legs"]:
            leg["pct"] = _move(t, leg["price"])
    return sorted(out, key=lambda t: t["last_at"], reverse=True)


def names(alerts: List[Dict[str, Any]], now: Optional[datetime] = None) -> List[str]:
    today = (now or datetime.now(ET)).strftime("%Y-%m-%d")
    want = [t["ticker"] for t in trades(alerts) if not t["closed"]]
    want += [a["ticker"] for a in reversed(alerts) if a["ticker"] and a["at"][:10] == today]
    return list(dict.fromkeys(want))[:MAX_NAMES]


def view(alerts: List[Dict[str, Any]], by_ticker: Dict[str, Dict[str, Any]], now: Optional[datetime] = None) -> Dict[str, Any]:
    """What the panel shows: open trades, today's alerts and trades closed in the last sessions, with the desk now."""
    today = (now or datetime.now(ET)).strftime("%Y-%m-%d")
    ts = trades(alerts)
    for t in ts:
        t["desk"] = reading(by_ticker.get(t["ticker"]))
        # a contract's levels are option premiums: never compared with the stock's price
        t["now_pct"] = _move(t, (t["desk"] or {}).get("price")) if not (t["contract"] or t["closed"]) else None
    return {
        "open": [t for t in ts if not t["closed"]],
        "closed": [t for t in ts if t["closed"]][:12],
        "today": [{**a, "now": reading(by_ticker.get(a["ticker"]))} for a in reversed(alerts) if a["at"][:10] == today],
        "names": names(alerts, now), "stored": len(alerts),
        "last_paste": max((a["pasted_at"] for a in alerts), default=None),
    }
