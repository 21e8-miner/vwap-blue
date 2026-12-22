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
