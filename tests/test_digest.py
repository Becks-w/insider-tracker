import datetime as dt
import io
import json
import os
import shutil
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from insider import alerts, cli, digest
from insider.timeutil import UTC

from tests.test_alerts import CFG, f144, tx

END = dt.datetime(2026, 12, 9, 12, 35, 0, tzinfo=UTC)          # Wed 20:35 SGT
SINCE = END - dt.timedelta(hours=24)
STATE0 = {"reported": {}}


def collect(txs, f144s, state=None, since=SINCE, end=END, prior=False):
    return digest.collect({"transactions": txs}, {"form144": f144s}, CFG, state or STATE0, since, end, prior, END)


def acc(n):
    return "0000000001-26-%06d" % n


def fresh_tx(**kw):
    kw.setdefault("accepted", "2026-12-09T03:00:00Z")
    kw.setdefault("filed", "2026-12-08")
    return tx(**kw)


class CollectTests(unittest.TestCase):
    def test_levels_window_and_caps(self):
        txs = [fresh_tx(acc=acc(1), insider="Buyer A", code="P", shares=20000, price=10)]               # [高] P_HIGH
        for i in range(7):                                                                              # 7 x [中] plan sells
            txs.append(fresh_tx(acc=acc(10 + i), insider="Plan %d" % i, shares=200000, price=10 + i, plan=True))
        txs.append(fresh_tx(acc=acc(30), insider="Old", shares=200000, price=50, plan=True,
                            accepted="2026-12-01T03:00:00Z", filed="2026-12-01"))                       # outside window
        d = collect(txs, [])
        self.assertEqual([a["rule"] for a in d["high"]], ["P_HIGH"])
        self.assertEqual(len(d["mid"]), 7)
        self.assertFalse(d["empty"])
        msg = digest.build_message(d, "2026-12-09")
        self.assertIn("[高] 新增提醒（1）", msg)
        self.assertIn("[中] 新增提醒（7）", msg)
        self.assertIn("…另有 2 条，见网站", msg)                 # cap 5 for [中]
        self.assertNotIn("Old", msg)
        self.assertEqual(msg.count("sec.gov/x/"), 1 + 5)       # EDGAR link per shown item (buy + 5 mid); trades deduped

    def test_trade_merge_and_dedupe_against_alerts(self):
        # one filing, three split lines, small sale (no alert) -> merged into one trade row
        rows = [fresh_tx(acc=acc(2), insider="Small Seller", shares=100, price=10 + i, plan=True, line="N%d" % i)
                for i in range(3)]
        big = fresh_tx(acc=acc(3), insider="Big Seller", shares=300000, price=20, plan=True)           # [中] alert
        d = collect(rows + [big], [])
        self.assertEqual(len(d["sells"]), 2)
        msg = digest.build_message(d, "2026-12-09")
        self.assertIn("卖出 2 笔", msg)
        self.assertIn("Small Seller", msg)
        self.assertEqual(msg.count("Big Seller"), 1)           # listed under [中] only, not repeated in top sells
        self.assertIn("300 股", msg)                            # merged shares of the 3 split lines

    def test_form144_section_and_stale_in_high(self):
        recent = f144(acc="0000000002-26-000010", value=50000, accepted="2026-12-09T02:00:00Z", filed="2026-12-08")
        stale = f144(acc="0000000002-26-000011", shares=500000, value=5_000_000, filed="2026-12-02",
                     accepted="2026-12-02T21:00:00Z")
        d = collect([], [recent, stale])
        self.assertEqual([a["rule"] for a in d["high"]], ["F144_STALE"])
        self.assertEqual([f["accession"] for f in d["f144_rest"]], ["0000000002-26-000010"])
        msg = digest.build_message(d, "2026-12-09")
        self.assertIn("新 Form 144 拟卖出（1）", msg)
        self.assertIn("未匹配 Form 4", msg)

    def test_empty_window(self):
        d = collect([fresh_tx(accepted="2026-11-01T03:00:00Z", filed="2026-11-01")], [])
        self.assertTrue(d["empty"])
        msg = digest.build_message(d, "2026-12-09")
        self.assertIn("本期无新增内部人申报", msg)
        self.assertIn("insider-tracker/#alerts", msg)
        self.assertIn("issues/1", msg)

    def test_reported_keys_not_repeated_and_grace(self):
        t = fresh_tx(acc=acc(5), insider="Seller", shares=300000, price=20, plan=True)
        d1 = collect([t], [])
        self.assertEqual(len(d1["mid"]), 1)
        state = digest.new_state(STATE0, d1["keys"], END, END)
        d2 = collect([t], [], state, since=END, end=END + dt.timedelta(days=1), prior=True)
        self.assertTrue(d2["empty"])                            # nothing repeated
        # a filing accepted before the window start but exposed late is still caught (grace), once
        late = fresh_tx(acc=acc(6), insider="Late", shares=300000, price=20, plan=True,
                        accepted="2026-12-08T20:00:00Z", filed="2026-12-08")
        d3 = collect([late], [], state, since=END, end=END + dt.timedelta(days=1), prior=True)
        self.assertEqual(len(d3["mid"]), 1)

    def test_html_escaping(self):
        t = fresh_tx(acc=acc(7), insider="Fish & <Chips> Trust", shares=300000, price=20, plan=True)
        msg = digest.build_message(collect([t], []), "2026-12-09")
        self.assertIn("Fish &amp; &lt;Chips&gt; Trust", msg)
        self.assertNotIn("<Chips>", msg)


class FormatTests(unittest.TestCase):
    def test_role_short(self):
        self.assertEqual(digest.role_short("董事/高管(Chief Executive Officer)/10%股东"), "董事/高管(CEO)/10%股东")

    def test_split_message(self):
        text = "\n".join("line %04d %s" % (i, "x" * 90) for i in range(200))
        parts = digest.split_message(text, 3900)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(p) <= 3900 for p in parts))
        self.assertEqual("\n".join(parts), text)

    def test_long_message_is_split_under_limit(self):
        txs = [fresh_tx(acc=acc(100 + i), insider="Insider %d" % i, shares=300000, price=20, plan=True) for i in range(40)]
        msg = digest.build_message(collect(txs, []), "2026-12-09")
        self.assertTrue(all(len(p) <= digest.MAX_LEN for p in digest.split_message(msg)))

    def test_window_bounds(self):
        mon = dt.datetime(2026, 12, 7, 12, 35, tzinfo=UTC)
        self.assertEqual(digest.window_bounds({}, mon), (mon - dt.timedelta(hours=72), False))
        self.assertEqual(digest.window_bounds({}, END), (END - dt.timedelta(hours=24), False))
        st = {"last_sent_utc": "2026-12-08T12:36:10Z", "window_end_utc": "2026-12-08T12:35:00Z"}
        self.assertEqual(digest.window_bounds(st, END), (dt.datetime(2026, 12, 8, 12, 35, tzinfo=UTC), True))


class SendTests(unittest.TestCase):
    def test_send_all_stops_on_failure_and_hides_token(self):
        logs = []
        calls = []

        def sender(token, chat, text):
            calls.append(text)
            raise urllib.error.URLError("boom https://api.telegram.org/botSECRET123/sendMessage")

        ok = digest.send_all("SECRET123", "1", ["a", "b"], sender=sender, log=logs.append)
        self.assertFalse(ok)
        self.assertEqual(len(calls), 1)
        self.assertNotIn("SECRET123", " ".join(logs))

    def test_send_all_ok(self):
        sent = []
        self.assertTrue(digest.send_all("t", "c", ["a", "b"], sender=lambda t, c, x: sent.append(x) or True))
        self.assertEqual(sent, ["a", "b"])


class RunTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.data = os.path.join(self.dir, "data")
        os.makedirs(self.data)
        from insider.fetch import write_json
        write_json(os.path.join(self.data, "transactions.json"),
                   {"generated_utc": "x", "transactions": [fresh_tx(acc=acc(9), insider="Seller", shares=300000, price=20, plan=True)]})
        write_json(os.path.join(self.data, "form144.json"), {"generated_utc": "x", "form144": []})
        with open(os.path.join(self.data, "meta.json"), "w") as fh:
            json.dump({"generated_utc": "2026-12-09T12:35:00Z"}, fh)

    def tearDown(self):
        shutil.rmtree(self.dir)

    def run_cli(self, *extra, env=None):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env or {}, clear=False), redirect_stdout(out), redirect_stderr(err):
            rc = cli.main(["digest", "--data-dir", self.data, "--config", os.path.join(self.dir, "none.json"), *extra])
        return rc, out.getvalue(), err.getvalue()

    def test_dry_run_prints_and_writes_nothing(self):
        rc, out, _ = self.run_cli("--dry-run")
        self.assertEqual(rc, 0)
        self.assertIn("内部人交易盘前摘要 · 2026-12-09", out)
        self.assertIn("Seller", out)
        self.assertFalse(os.path.exists(os.path.join(self.data, "digest_state.json")))

    def test_missing_secrets_skips_without_failing(self):
        env = {"TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": ""}
        with mock.patch.object(digest, "send_part") as sp:
            rc, out, err = self.run_cli(env=env)
        self.assertEqual(rc, 0)
        sp.assert_not_called()
        self.assertIn("跳过发送", err)
        self.assertFalse(os.path.exists(os.path.join(self.data, "digest_state.json")))

    def test_send_writes_state_and_second_run_is_empty(self):
        env = {"TELEGRAM_BOT_TOKEN": "TOKEN-SHOULD-NOT-LEAK", "TELEGRAM_CHAT_ID": "42"}
        with mock.patch.object(digest, "send_part", return_value=True) as sp:
            rc, out, err = self.run_cli(env=env)
        self.assertEqual(rc, 0)
        sp.assert_called_once()
        self.assertNotIn("TOKEN-SHOULD-NOT-LEAK", out + err)
        st = json.load(open(os.path.join(self.data, "digest_state.json")))
        self.assertEqual(st["window_end_utc"], "2026-12-09T12:35:00Z")
        self.assertTrue(any(k.startswith("S_PLAN_LARGE|") for k in st["reported"]))
        rc, out, _ = self.run_cli("--dry-run")
        self.assertIn("本期无新增内部人申报", out)

    def test_failed_send_keeps_state_and_returns_1(self):
        env = {"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": "1"}
        with mock.patch.object(digest, "send_part", side_effect=RuntimeError("x")):
            rc, _, _ = self.run_cli(env=env)
        self.assertEqual(rc, 1)
        self.assertFalse(os.path.exists(os.path.join(self.data, "digest_state.json")))


if __name__ == "__main__":
    unittest.main()
