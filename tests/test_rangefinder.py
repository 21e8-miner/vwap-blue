"""
The pasted alert feed (rangefinder.py) and its place in the desk. The text below has the layout a browser copies
from the feed page, with placeholder names and wording: the real alerts are the publisher's and stay out of the repo.
"""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app                       # noqa: E402
import rangefinder as rf         # noqa: E402
from test_desk_api import fake_analyze, fake_fetch      # noqa: E402

NOW = datetime(2026, 1, 6, 10, 0, tzinfo=rf.ET)


def card(kind, stamp, *body, tk="AAA", name="Placeholder A", label="Result"):
    return "\n".join([kind, stamp, "", *body, "", tk, name, "", " 0.6%", label, "1.23"]) + "\n"


TOP = "Alert Feed\nToday's Tickers\n\nOPEN\nLONG\n9:28 AM\n\n01/06/2026\n\nBBB\nPlaceholder B\n\n 0.4%\nSince open\n50\ntext b\n\n" \
      "No other alerts\n\nChronological Feed\n\n"
PAGE = TOP + "".join([
    card("OPEN", "01/06/2026 | 9:28 AM @ 50", "PatternName", "", "Target 52", "", "text b", tk="BBB", name="Placeholder B", label="Since open"),
    "WATCH\n01/06/2026 | 8:45 AM\n\nwatch text.\n\nCCC\nPlaceholder C\n\nDay\n\ndecline changeValue%\n9.5\n",
    card("CLOSE", "01/05/2026 | 10:14 AM @ 99", "advance changeValue%", "closing."),
    card("TRIM", "01/05/2026 | 9:56 AM @ 98", "Stop 100.5", "", "trimming."),
    card("COMMENT", "01/05/2026 | 9:42 AM", "Stop 101", "", "stop."),
    card("OPEN", "01/05/2026 | 9:42 AM @ 100", "We're going SHORT AAA at 100."),
    "COMMENT\n01/05/2026 | 8:42 AM\n\ngeneral comment.\n\n",
    card("CLOSE", "01/02/2026 | 12:41 PM @ 1.5", "closing calls.", tk="BBB", name="$11.5C exp 02Jan26"),
]) + "\nLoad More\nAlert Feed\nMovers\nTrade History\n"


class TestParse(unittest.TestCase):

    def setUp(self):
        self.alerts = rf.parse(PAGE)["alerts"]

    def test_every_card_is_read_once(self):
        self.assertEqual([a["kind"] for a in self.alerts],
                         ["OPEN", "WATCH", "CLOSE", "TRIM", "COMMENT", "OPEN", "COMMENT", "CLOSE"])
        a = self.alerts[0]
        self.assertEqual((a["ticker"], a["price"], a["target"], a["pattern"], a["text"], a["at"]),
                         ("BBB", 50.0, 52.0, "PatternName", "text b", "2026-01-06 09:28"))
        self.assertEqual((self.alerts[6]["ticker"], self.alerts[6]["text"]), (None, "general comment."))
        self.assertEqual((self.alerts[7]["ticker"], self.alerts[7]["contract"]), ("BBB", "$11.5C exp 02Jan26"))

    def test_side_comes_from_the_top_card_or_the_words_and_is_never_guessed(self):
        self.assertEqual(self.alerts[0]["side"], "long")      # only the top card says so
        self.assertEqual(self.alerts[5]["side"], "short")
        bare = rf.parse(card("OPEN", "01/06/2026 | 9:28 AM @ 50", "text b"))["alerts"][0]
        self.assertIsNone(bare["side"])

    def test_a_card_cut_off_by_the_copy_is_reported(self):
        got = rf.parse("TRIM\n01/05/2026 | 9:56 AM @ 98\n\ntrimm")
        self.assertEqual((got["alerts"], got["unread"]), ([], 1))
        self.assertEqual(rf.parse("not the feed"), {"alerts": [], "unread": 0})


    def test_a_copy_that_keeps_the_labels_in_lower_case_reads_the_same(self):
        soft = PAGE
        for word in ("OPEN", "WATCH", "CLOSE", "TRIM", "COMMENT", "LONG"):
            soft = soft.replace(f"{word}\n", f"{word.capitalize()}\n")
        self.assertNotEqual(soft, PAGE)
        self.assertEqual(rf.parse(soft), rf.parse(PAGE))


class TestStore(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "alerts.jsonl"

    def tearDown(self):
        self.dir.cleanup()

    def test_pasting_again_adds_nothing_and_a_late_side_is_filled_in(self):
        chron_only = PAGE[len(TOP):]
        self.assertEqual(rf.ingest(chron_only, NOW, path=self.path), {"read": 8, "new": 8, "unread": 0})
        self.assertIsNone(rf.trades(rf.load(self.path))[0]["side"])
        self.assertEqual(rf.ingest(PAGE, NOW, path=self.path)["new"], 0)
        self.assertEqual(rf.trades(rf.load(self.path))[0]["side"], "long")

    def test_only_same_day_alerts_keep_the_desks_reading(self):
        rf.ingest(PAGE, NOW, row_for=lambda t: {"price": 49.0, "blue": 48.0}, path=self.path)
        kept = {a["at"][:10] for a in rf.load(self.path) if a["desk"]}
        self.assertEqual(kept, {"2026-01-06"})

    def test_trades_thread_in_order_with_moves_in_the_trades_direction(self):
        rf.ingest(PAGE, NOW, path=self.path)
        alerts = rf.load(self.path)
        by = {(t["ticker"], t["contract"]): t for t in rf.trades(alerts)}
        a = by[("AAA", None)]
        self.assertEqual((a["side"], a["entry"], a["stop"], a["closed"]), ("short", 100.0, 100.5, "2026-01-05 10:14"))
        self.assertEqual([leg["pct"] for leg in a["legs"]], [2.0, 1.0])
        self.assertIsNone(by[("BBB", "$11.5C exp 02Jan26")]["legs"][0]["pct"])      # its OPEN was not pasted
        self.assertEqual(rf.names(alerts, NOW), ["BBB", "CCC"])                      # AAA is closed and not today's

    def test_a_damaged_file_is_not_overwritten(self):
        self.path.write_text("{broken\n")
        with self.assertRaises(ValueError):
            rf.ingest(PAGE, NOW, path=self.path)
        self.assertEqual(self.path.read_text(), "{broken\n")


@unittest.skipUnless(shutil.which("node"), "node not installed")
class TestPagePort(unittest.TestCase):
    """rangefinder.js reads the same text the same way."""

    def test_the_page_reads_what_the_desk_reads(self):
        root = Path(rf.__file__).resolve().parent
        js = (f"const R=require({json.dumps(str(root / 'rangefinder.js'))});const t={json.dumps(PAGE)};"
              "const p=R.parse(t),m=R.merge([],p),again=R.merge(m.alerts,p);"
              "console.log(JSON.stringify({p,m,again:again.added,trades:R.trades(m.alerts),names:R.names(m.alerts,'2026-01-06')}))")
        got = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
        want = rf.parse(PAGE)
        fields = ("kind", "at", "price", "ticker", "contract", "side", "target", "stop")
        pick = lambda rows, ks: [[r[k] for k in ks] for r in rows]                      # noqa: E731
        self.assertEqual(pick(got["p"]["alerts"], fields), pick(want["alerts"], fields))
        self.assertEqual((got["p"]["unread"], got["m"]["added"], got["again"]), (0, 8, 0))
        self.assertNotIn("text", got["m"]["alerts"][0])                                   # wording is not kept
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "a.jsonl"
            rf.ingest(PAGE, NOW, path=path)
            alerts = rf.load(path)
        keys = ("ticker", "contract", "side", "entry", "opened", "stop", "target", "closed")
        self.assertEqual(pick(got["trades"], keys), pick(rf.trades(alerts), keys))
        self.assertEqual(got["names"], rf.names(alerts, NOW))

    def run_js(self, body):
        root = Path(rf.__file__).resolve().parent
        js = f"const R=require({json.dumps(str(root / 'rangefinder.js'))}),E=require({json.dumps(str(root / 'engine.js'))});{body}"
        return json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)

    # two regular sessions of 5m bars (Jan 5 and 6 2026, EST), opens rising 0.1 a bar on the second day
    BARS = """const bars=E.prepBars([5,6].flatMap(d=>Array.from({length:78},(_,i)=>{const o=d===5?100:100+i/10;
      return {ts:Date.UTC(2026,0,d,14,30)+i*300000,o,h:o+.1,l:o-.1,c:o+.05,v:1000}})));
      const T=(o)=>({ticker:'AAA',contract:null,side:'long',opened:'2026-01-06 10:02',entry:100.6,stop:null,target:null,
        stop_at:null,target_at:null,legs:[],closed:null,...o});"""

    def test_a_follower_fills_on_the_bar_after_the_alert(self):
        got = self.run_js(self.BARS + """const t=T({closed:'2026-01-06 11:00',legs:[{kind:'CLOSE',at:'2026-01-06 11:00',price:102}]});
          console.log(JSON.stringify([R.scoreTrade(t,bars,E),R.scoreTrade(t,bars.filter(b=>b.ts<Date.UTC(2026,0,6,15,0)||b.ts>=Date.UTC(2026,0,6,15,5)),E)]))""")
        row = got[0]
        self.assertAlmostEqual(row["fill"], 100.7)                      # 10:02 → the 10:05 bar's open
        self.assertEqual((row["wait"], row["printed"], row["vwap"]), (3, True, "with"))
        self.assertAlmostEqual(row["quoted"], (102 / 100.6 - 1) * 100 - 0.08)
        self.assertAlmostEqual(row["followed"], (101.9 / 100.7 - 1) * 100 - 0.08)      # 11:00 → 11:05
        # the bar the alert fell in had not closed, so taking it away changes nothing the desk read
        self.assertEqual((row["blue"], row["grade"]), (got[1]["blue"], got[1]["grade"]))

    def test_one_minute_bars_set_the_fills_when_they_cover_the_trade(self):
        got = self.run_js(self.BARS + """const fine=E.prepBars(Array.from({length:60},(_,i)=>({ts:Date.UTC(2026,0,6,15,0)+i*60000,o:200+i,h:201+i,l:190+i,c:200+i,v:9})));
          const t=T({closed:'2026-01-06 10:04',legs:[{kind:'CLOSE',at:'2026-01-06 10:04',price:102}]});
          const a=R.scoreTrade(t,bars,E,fine),b=R.scoreTrade(t,bars,E,fine.slice(0,4)),c={...a,key:'c',ticker:'ZZZ',followed:9};
          console.log(JSON.stringify([a,b,R.summarize([a,c])]))""")
        self.assertEqual((got[0]["res"], got[0]["fill"], got[0]["blue"]), (1, 203, got[1]["blue"]))
        self.assertAlmostEqual(got[0]["worst"], (193 / 203 - 1) * 100)
        self.assertEqual((got[1]["res"], got[1]["worst"]), (5, None))       # 1m bars stop short: 5m for both fills, one bar
        self.assertEqual((got[2]["best"], got[2]["followed_rest"]["n"]), ("ZZZ", 1))
        self.assertAlmostEqual(got[2]["followed_rest"]["mean"], got[0]["followed"])

    def test_buy_it_is_a_long(self):
        text = card("OPEN", "01/06/2026 | 9:28 AM @ 50", "buy it.")
        self.assertEqual(rf.parse(text)["alerts"][0]["side"], "long")
        self.assertEqual(self.run_js(f"console.log(JSON.stringify(R.parse({json.dumps(text)}).alerts[0].side))"), "long")

    def test_levels_count_from_when_they_were_stated(self):
        got = self.run_js(self.BARS + """console.log(JSON.stringify([
          R.scoreTrade(T({target:101,target_at:'2026-01-06 10:02',stop:100.5,stop_at:'2026-01-06 10:02'}),bars,E),
          R.scoreTrade(T({side:'short',stop:101,stop_at:'2026-01-06 12:00'}),bars,E)]))""")
        self.assertEqual((got[0]["target_hit"], got[0]["stop_hit"]), ("2026-01-06 10:15", None))
        self.assertEqual(got[1]["stop_hit"], "2026-01-06 12:05")

    def test_what_cannot_be_scored_says_why(self):
        got = self.run_js(self.BARS + """console.log(JSON.stringify([T({contract:'$1C exp 02Jan26'}),T({side:null}),T({opened:null}),
          T({opened:'2025-12-01 10:00'}),T({opened:'2026-01-06 19:00'})].map(t=>R.scoreTrade(t,bars,E).skip)))""")
        self.assertEqual(got, ["option: no option bars", "side not stated", "its OPEN was not pasted", "older than the bars",
                               "no bar within 15 min of the alert"])

    def test_the_statistics_are_honest_py(self):
        import honest
        xs = [(i * 37 % 11 - 4) / 3 for i in range(40)]
        for groups in (1, 5, 10, 34):
            sess = [str(i % groups) for i in range(40)]
            got = self.run_js(f"console.log(JSON.stringify(R.clustered({json.dumps([dict(x=x, session=c) for x, c in zip(xs, sess)])},'x')))")
            want = honest.clustered(xs, sess)
            self.assertAlmostEqual(got["mean"], want["mean"], 4)
            self.assertEqual(got["verdict"], honest.verdict(want))
            if want["se"] is not None:
                self.assertAlmostEqual(got["se"], want["se"], 4)
        crit = self.run_js("console.log(JSON.stringify([10,21,35,61,90,400].map(R.tCritical)))")
        for a, b in zip(crit, [honest.t_critical(g) for g in (10, 21, 35, 61, 90, 400)]):
            self.assertAlmostEqual(a, b, 6)

    def test_lower_case_labels_read_the_same_on_the_page(self):
        soft = PAGE.replace("OPEN\n", "Open\n").replace("CLOSE\n", "Close\n").replace("LONG\n", "Long\n").replace("TRIM\n", "Trim\n")
        got = self.run_js(f"console.log(JSON.stringify([R.parse({json.dumps(PAGE)}),R.parse({json.dumps(soft)})]))")
        self.assertEqual(got[0], got[1])

    def test_both_public_copies_load_it(self):
        root = Path(rf.__file__).resolve().parent
        self.assertIn('<script src="rangefinder.js"></script>', (root / "index.html").read_text(encoding="utf-8"))
        self.assertEqual((root / "rangefinder.js").read_bytes(), (root / "cf-pages" / "rangefinder.js").read_bytes())


class TestDesk(unittest.TestCase):

    def test_feed_names_are_graded_but_stay_out_of_the_table_and_the_ledger(self):
        seen = []
        saved = dict(app._last)
        try:
            with mock.patch.object(app, "batch_fetch", fake_fetch), mock.patch.object(app, "analyze", fake_analyze), \
                 mock.patch.object(app, "_apply_one_conflict", lambda *a, **k: None), \
                 mock.patch.object(app, "_feed_names", lambda: ["AAA", "ZZZ"]), \
                 mock.patch.object(app, "LEDGER_ON", True), mock.patch.object(app, "_forward_brief", lambda: None), \
                 mock.patch.object(app.ledger, "record", lambda rows, **k: seen.extend(rows) or 0):
                out = app.run_scan(["AAA", "BBB"], 16, grade_min="C")
                self.assertIn("ZZZ", app._last["by_ticker"])
        finally:
            app._last.clear()
            app._last.update(saved)
        self.assertEqual(sorted(r["ticker"] for r in out["results"]), ["AAA", "BBB"])
        self.assertEqual(sorted(seen), ["AAA", "BBB"])
        self.assertEqual(out["meta"]["pool_scanned"], 2)


if __name__ == "__main__":
    unittest.main()
