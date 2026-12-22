/* rangefinder.js — the public page's Rangefinder filter: reads the Hit the Bid alert feed a visitor pastes.
   A port of rangefinder.py (tests/test_rangefinder.py runs both on one text). The page never opens the feed's
   site, and no alert ships with it: what is pasted stays in that browser, without the alerts' wording.
   Pure, so the test can run it under node; the page loads it as window.VWAPRangefinder. */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.VWAPRangefinder = factory();
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const STAMP = /^(\d{1,2})\/(\d{1,2})\/(\d{4})\s*\|\s*(\d{1,2}):(\d{2})\s*([AP])M(?:\s*@\s*\$?([\d,]*\.?\d+))?$/i;
  const KIND = /^[A-Z][A-Z ]{1,19}$/;
  const SYMBOL = /^[A-Z][A-Z0-9]{0,5}(?:[.\-][A-Z]{1,4})?$/;
  const CONTRACT = /^\$\d+(?:\.\d+)?[CP]\s+exp\s+\d{1,2}[A-Za-z]{3}\d{2}$/;
  const LEVEL = /^(Target|Stop)\s+\$?([\d,]*\.?\d+)$/i;
  const NOISE = /^(?:(?:advance|decline)?\s*changeValue%?|[+-]?[\d.,]+\s*%)$/i;
  const SAYS_SIDE = /\b(?:going|been|we're|we are|i'm|i am)\s+(long|short)\b/i;
  const QUOTE = ["Day", "Since open", "Result"];
  const MAX_NAMES = 40, MAX_STORED = 1000;
  const num = s => (s ? +s.replace(/,/g, "") : null);
  const two = x => String(x).padStart(2, "0");

  // "YYYY-MM-DD HH:MM", or null for an impossible date or time
  function when(mo, d, y, h, mi, ap) {
    mo = +mo; d = +d; y = +y; h = +h; mi = +mi;
    const day = new Date(Date.UTC(y, mo - 1, d));
    if (day.getUTCMonth() !== mo - 1 || day.getUTCDate() !== d || h < 1 || h > 12 || mi > 59) return null;
    return `${y}-${two(mo)}-${two(d)} ${two((h % 12) + (/p/i.test(ap) ? 12 : 0))}:${two(mi)}`;
  }
  function hash(s) { let h = 5381; for (let i = 0; i < s.length; i++) h = ((h * 33) ^ s.charCodeAt(i)) >>> 0; return h.toString(36); }

  // the Today's Tickers cards state LONG or SHORT, which the chronological cards leave to their text
  function carouselSides(lines) {
    const out = {};
    for (let i = 0; i + 3 < lines.length; i++) {
      if (lines[i] !== "LONG" && lines[i] !== "SHORT") continue;
      const m = STAMP.exec(`${lines[i + 2]} | ${lines[i + 1]}`);
      const at = m && when(...m.slice(1, 7));
      if (at) out[`${at}|${lines[i + 3]}`] = lines[i].toLowerCase();
    }
    return out;
  }

  function card(kind, at, price, body, sides) {
    const a = { kind, at, price, ticker: null, contract: null, side: null, target: null, stop: null };
    const quote = body.findIndex(s => QUOTE.includes(s));
    for (let i = quote - 1; i >= 0; i--) {
      if (!SYMBOL.test(body[i]) || body[i] === "OPTION") continue;
      a.ticker = body[i];
      a.contract = body.slice(i + 1, quote).filter(s => CONTRACT.test(s)).pop() || null;
      body = body.slice(0, i);
      break;
    }
    let words = [];
    for (const s of body) {
      const lv = LEVEL.exec(s);
      if (lv) a[lv[1].toLowerCase()] = num(lv[2]);
      else if (!NOISE.test(s)) words.push(s);
    }
    if (a.ticker === null) words = words.slice(0, 1);
    else if (words.length > 1 && words[0].length <= 40 && !/[.!?…]$/.test(words[0])) words.shift();
    const text = words.join(" ");
    if (a.ticker && !a.contract) {
      const said = kind === "OPEN" ? SAYS_SIDE.exec(text) : null;
      a.side = sides[`${at}|${a.ticker}`] || (said ? said[1].toLowerCase() : null);
    }
    a.key = [at, kind, a.ticker, a.contract, price, hash(text)].map(x => x ?? "").join("|");
    return a;
  }

  function parse(text) {
    const lines = String(text || "").split(/\r?\n/).map(s => s.replace(/\u00a0/g, " ").trim()).filter(Boolean);
    const sides = carouselSides(lines), starts = [], alerts = [];
    let unread = 0;
    for (let i = 1; i < lines.length; i++) if (STAMP.test(lines[i]) && KIND.test(lines[i - 1])) starts.push(i);
    starts.forEach((i, n) => {
      const end = n + 1 < starts.length ? starts[n + 1] - 1 : lines.length;
      const m = STAMP.exec(lines[i]), at = when(...m.slice(1, 7));
      const a = at && card(lines[i - 1], at, num(m[7]), lines.slice(i + 1, end), sides);
      if (!a || (a.ticker === null && a.kind !== "COMMENT")) unread++;
      else alerts.push(a);
    });
    return { alerts, unread };                                   // page order: newest first
  }

  // stored alerts (oldest first) plus what a new paste adds; returns a new list
  function merge(stored, parsed) {
    const out = stored.map(a => ({ ...a })), known = new Map(out.map(a => [a.key, a]));
    let added = 0;
    for (const a of [...parsed.alerts].reverse()) {
      const old = known.get(a.key);
      if (old) { if (a.side && !old.side) old.side = a.side; continue; }
      const mine = { ...a };
      known.set(a.key, mine); out.push(mine); added++;
    }
    out.sort((x, y) => (x.at < y.at ? -1 : x.at > y.at ? 1 : 0));  // stable: one minute keeps its order
    return { alerts: out.slice(-MAX_STORED), added };
  }

  function trades(alerts) {
    const live = new Map(), out = [];
    for (const a of alerts) {
      if (!a.ticker || a.kind === "WATCH") continue;
      const k = `${a.ticker}|${a.contract || ""}`;
      let t = live.get(k);
      if (a.kind === "OPEN" || (!t && (a.kind === "TRIM" || a.kind === "CLOSE"))) {
        t = { ticker: a.ticker, contract: a.contract, side: null, entry: null, opened: null, stop: null, target: null, closed: null };
        live.set(k, t); out.push(t);
        if (a.kind === "OPEN") { t.entry = a.price; t.opened = a.at; }
      }
      if (!t) continue;
      t.side = t.side || a.side;
      if (a.stop !== null) t.stop = a.stop;
      if (a.target !== null) t.target = a.target;
      t.last_at = a.at;
      if (a.kind === "CLOSE") { t.closed = a.at; live.delete(k); }
    }
    return out.sort((x, y) => (x.last_at > y.last_at ? -1 : x.last_at < y.last_at ? 1 : 0));
  }

  const openTrades = alerts => trades(alerts).filter(t => !t.closed);
  function names(alerts, today) {                                // open trades, then today's alerts, newest first
    const now = [...alerts].reverse().filter(a => a.ticker && a.at.slice(0, 10) === today);
    return [...new Set([...openTrades(alerts), ...now].map(x => x.ticker))].slice(0, MAX_NAMES);
  }

  return { parse, merge, trades, openTrades, names };
});
