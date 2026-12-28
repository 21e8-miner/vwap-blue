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
  const KIND = /^[A-Z][A-Z ]{1,19}$/i;      // the page draws labels in capitals; some copies keep "Close"
  const SYMBOL = /^[A-Z][A-Z0-9]{0,5}(?:[.\-][A-Z]{1,4})?$/;
  const CONTRACT = /^\$\d+(?:\.\d+)?[CP]\s+exp\s+\d{1,2}[A-Za-z]{3}\d{2}$/;
  const LEVEL = /^(Target|Stop)\s+\$?([\d,]*\.?\d+)$/i;
  const NOISE = /^(?:(?:advance|decline)?\s*changeValue%?|[+-]?[\d.,]+\s*%)$/i;
  const SAYS_SIDE = /\b(?:going|been|we're|we are|i'm|i am)\s+(long|short)\b/i;
  const SAYS_BUY = /\bbuy(?:ing)? it\b/i;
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
      if (!/^(long|short)$/i.test(lines[i])) continue;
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
      if (!a.side && kind === "OPEN" && SAYS_BUY.test(text)) a.side = "long";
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
      const a = at && card(lines[i - 1].toUpperCase(), at, num(m[7]), lines.slice(i + 1, end), sides);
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
        t = { ticker: a.ticker, contract: a.contract, side: null, entry: null, opened: null, stop: null, target: null, stop_at: null, target_at: null, legs: [], closed: null };
        live.set(k, t); out.push(t);
        if (a.kind === "OPEN") { t.entry = a.price; t.opened = a.at; }
      }
      if (!t) continue;
      t.side = t.side || a.side;
      if (a.stop !== null) { t.stop = a.stop; t.stop_at = a.at; }
      if (a.target !== null) { t.target = a.target; t.target_at = a.at; }
      t.last_at = a.at;
      if (a.kind === "TRIM" || a.kind === "CLOSE") t.legs.push({ kind: a.kind, at: a.at, price: a.price });
      if (a.kind === "CLOSE") { t.closed = a.at; live.delete(k); }
    }
    return out.sort((x, y) => (x.last_at > y.last_at ? -1 : x.last_at < y.last_at ? 1 : 0));
  }

  const openTrades = alerts => trades(alerts).filter(t => !t.closed);
  function names(alerts, today) {                                // open trades, then today's alerts, newest first
    const now = [...alerts].reverse().filter(a => a.ticker && a.at.slice(0, 10) === today);
    return [...new Set([...openTrades(alerts), ...now].map(x => x.ticker))].slice(0, MAX_NAMES);
  }

  /* ── scorecard: each stock trade against real bars ──────────────────────────────────
     Alerts are stamped to the minute, so a follower's price is the open of the first bar that starts after
     that minute: a minute later on 1-minute bars, up to 5 on 5-minute bars. The desk's reading uses only bars that had closed by the alert. */
  const BAR_MIN = 5, MAX_WAIT_MIN = 15, READ_DAYS = 14;
  const clock = at => [at.slice(0, 10), +at.slice(11, 13) * 60 + +at.slice(14, 16)];

  function fillAfter(bars, at) {
    const [day, m] = clock(at);
    const i = bars.findIndex(b => b.d > day || (b.d === day && b.mins > m));
    if (i < 0 || bars[i].d !== day || bars[i].mins - m > MAX_WAIT_MIN) return null;
    const wait = bars[i].mins - m;
    return { i, price: bars[i].o, wait, ms: bars[i].ts - wait * 60000 };
  }

  // did the quoted price trade in the bar holding the alert, or the bar before it? null when neither exists
  function printed(bars, at, price) {
    const [day, m] = clock(at);
    const near = bars.filter(b => b.d === day && b.mins <= m && b.mins > m - 2 * BAR_MIN);
    if (!near.length || price == null) return null;
    return near.some(b => b.l - 0.005 <= price && price <= b.h + 0.005);
  }

  const move = (side, from, to) => (side === "short" ? -1 : 1) * (to / from - 1) * 100;
  const tradeKey = t => [t.ticker, t.opened, t.entry, t.side, ...t.legs.map(l => `${l.at}@${l.price}`)].join("|");

  // worst move against the trade between a follower's two fills; null when both are on one bar
  function worst(bars, from, to, side) {
    const held = bars.slice(from.i, to.i);
    return held.length ? Math.min(0, ...held.map(b => move(side, from.price, side === "short" ? b.h : b.l))) : null;
  }

  // one trade; `skip` says why it cannot be scored. `fine`: 1-minute bars, used for the fills when they cover them all
  function scoreTrade(t, bars, E, fine) {
    const row = { key: tradeKey(t), ticker: t.ticker, side: t.side, opened: t.opened, entry: t.entry, closed: t.closed };
    const no = why => ({ ...row, skip: why });
    if (t.contract) return no("option: no option bars");
    if (!t.opened || t.entry == null) return no("its OPEN was not pasted");
    if (!t.side) return no("side not stated");
    if (!bars || !bars.length) return no("no bars");
    if (bars[0].d > t.opened.slice(0, 10)) return no("older than the bars");
    const ats = [t.opened, ...(t.closed ? t.legs.map(l => l.at) : [])];
    const useFine = !!(fine && fine.length && ats.every(at => fillAfter(fine, at)));
    const tape = useFine ? fine : bars;
    row.res = useFine ? 1 : BAR_MIN;
    const f = fillAfter(tape, t.opened);
    if (!f) return no("no bar within 15 min of the alert");
    const seen = bars.filter(b => b.ts + BAR_MIN * 60000 <= f.ms && b.ts >= f.ms - READ_DAYS * 86400000);
    const a = E.analyze(t.ticker, seen, { nowMs: f.ms });
    const today = a.focus_day === t.opened.slice(0, 10);              // else blue is a past session's
    const blue = !a.error && today && a.blue != null ? a.blue : null;
    Object.assign(row, {
      session: t.opened.slice(0, 10), printed: printed(bars, t.opened, t.entry), fill: f.price, wait: f.wait,
      late: move(t.side, t.entry, f.price),                           // + = the follower paid up by this much
      blue, orange: blue != null ? a.orange : null, dist_std: blue != null ? a.dist_std : null,
      vwap: blue == null ? null : (t.entry >= blue) === (t.side === "long") ? "with" : "against",
      grade: blue != null ? a.grade : null, signal: blue != null ? a.signal : null, desk_side: blue != null ? a.side : null,
    });
    const cost = E.COST[E.isCrypto(t.ticker) ? "crypto" : "equity"] * 100;
    if (t.closed) {
      const last = t.legs[t.legs.length - 1], x = fillAfter(tape, last.at);
      if (last.price == null || !x) return no("no bar within 15 min of the close");
      row.quoted = move(t.side, t.entry, last.price) - cost;
      row.followed = move(t.side, f.price, x.price) - cost;
      const outs = t.legs.map(l => (l.price == null ? null : fillAfter(tape, l.at)));
      row.worst = worst(tape, f, x, t.side);
      row.exits = outs.length;
      row.split = outs.every(Boolean) ? outs.reduce((s, o) => s + move(t.side, f.price, o.price), 0) / outs.length - cost : null;
    } else {
      const long = t.side === "long", px = bars[bars.length - 1].c;
      const first = (at, hit) => { const g = at && fillAfter(bars, at); const b = g && bars.slice(g.i).find(hit); return b ? `${b.d} ${two(Math.floor(b.mins / 60))}:${two(b.mins % 60)}` : null; };
      row.now = move(t.side, f.price, px); row.price = px;
      row.stop_hit = t.stop == null ? null : first(t.stop_at, b => (long ? b.l <= t.stop : b.h >= t.stop));
      row.target_hit = t.target == null ? null : first(t.target_at, b => (long ? b.h >= t.target : b.l <= t.target));
    }
    return row;
  }

  /* honest.py: mean with a session-clustered (CR1) error, and a verdict only from 10 sessions on */
  const T975 = [12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228, 2.201, 2.179, 2.160, 2.145, 2.131, 2.120,
    2.110, 2.101, 2.093, 2.086, 2.080, 2.074, 2.069, 2.064, 2.060, 2.056, 2.052, 2.048, 2.045, 2.042];
  function tCritical(clusters) {
    const df = Math.max(1, clusters - 1);
    if (df <= 30) return Math.max(2, T975[df - 1]);
    const pts = [[30, 2.042], [40, 2.021], [60, 2.0], [120, 1.98], [Infinity, 1.96]];
    const i = pts.findIndex(p => p[0] >= df), [lo, vlo] = pts[i - 1], [hi, vhi] = pts[i];
    return Math.max(2, vlo + (1 / lo - 1 / df) / (1 / lo - 1 / hi) * (vhi - vlo));
  }
  const MIN_SESSIONS = 10;
  function clustered(rows, field) {
    const xs = rows.filter(r => r[field] != null), n = xs.length;
    if (!n) return { n: 0, clusters: 0, mean: null, se: null, t: null, verdict: "insufficient" };
    const mean = xs.reduce((s, r) => s + r[field], 0) / n, by = new Map();
    for (const r of xs) by.set(r.session, (by.get(r.session) || 0) + r[field] - mean);
    const g = by.size;
    const se = g < 2 ? null : Math.sqrt(g / (g - 1) * [...by.values()].reduce((s, v) => s + v * v, 0)) / n;
    const t = se > 0 ? mean / se : null, crit = tCritical(g);
    const verdict = t === null || g < MIN_SESSIONS ? "insufficient" : t >= crit ? "positive" : t <= -crit ? "negative" : "inconclusive";
    return { n, clusters: g, mean, se, t, verdict };
  }
  function summarize(rows) {
    const done = rows.filter(r => !r.skip && r.closed), skipped = {};
    for (const r of rows) if (r.skip) skipped[r.skip] = (skipped[r.skip] || 0) + 1;
    const audited = rows.filter(r => !r.skip && r.printed != null);
    const best = done.length > 1 ? done.reduce((a, b) => (b.followed > a.followed ? b : a)) : null;
    const rest = done.filter(r => r !== best);
    return {
      best: best && best.ticker, quoted_rest: clustered(best ? rest : [], "quoted"), followed_rest: clustered(best ? rest : [], "followed"),
      quoted: clustered(done, "quoted"), followed: clustered(done, "followed"), split: clustered(done, "split"),
      with_vwap: clustered(done.filter(r => r.vwap === "with"), "followed"),
      against_vwap: clustered(done.filter(r => r.vwap === "against"), "followed"),
      late: clustered(rows.filter(r => !r.skip), "late"),
      printed: audited.filter(r => r.printed).length, audited: audited.length, skipped, min_sessions: MIN_SESSIONS,
    };
  }

  return { parse, merge, trades, openTrades, names, scoreTrade, tradeKey, summarize, clustered, tCritical };
});
