import argparse
import datetime as dt
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

from insider import alerts, changes, fetch, parse
from insider.match import match_form144
from insider.timeutil import UTC

FIX = os.path.join(os.path.dirname(__file__), "fixtures")
NOW = dt.datetime(2026, 12, 8, 6, 0, 0, tzinfo=UTC)   # Tuesday
CFG = alerts.load_config(None)
TH = CFG["thresholds"]


def tx(acc="0000000001-26-000001", insider="Doe Jane", code="S", shares=1000.0, price=10.0, plan=False,
       stc=False, form="4", filed="2026-12-07", accepted="2026-12-07T21:00:00Z", ticker="NVDA",
       trade_date="2026-12-04", derivative=False, line="N1"):
    return {"ticker": ticker, "cik": 1045810, "form": form, "accession": acc, "filed": filed,
            "accepted_utc": accepted, "url": "https://www.sec.gov/x/%s-index.htm" % acc, "id": acc + "#" + line,
            "insider": insider, "role_label": "高管(CFO)", "derivative": derivative, "code": code,
            "trade_date": trade_date, "shares": shares, "price": price,
            "amount": round(shares * price, 2) if price is not None else None,
            "is_10b5_1": plan, "sell_to_cover": stc, "plan_adopted": "May 1, 2026" if plan else ""}


def f144(acc="0000000002-26-000001", shares=1000.0, value=10000.0, filed="2026-12-07",
         accepted="2026-12-07T21:00:00Z", matched=False, insider="Doe Jane"):
    return {"ticker": "NVDA", "form": "144", "accession": acc, "filed": filed, "accepted_utc": accepted,
            "url": "https://www.sec.gov/y/%s-index.htm" % acc, "insider": insider, "relationship": "Officer, Director",
            "shares": shares, "value": value, "approx_sale_date": filed, "is_10b5_1": True, "matched": matched,
            "match_ratio": 1.0 if matched else 0.0}


def rules(lst):
    return sorted((a["level"], a["rule"]) for a in lst)


class TestGrading(unittest.TestCase):
    def test_purchase_levels(self):
        out = alerts.grade_form4([tx(code="P", shares=10000, price=10.0, acc="A"),     # $100k -> 高
                                  tx(code="P", shares=100, price=10.0, acc="B")], TH)  # $1k  -> 中
        self.assertEqual(rules(out), [("中", "P"), ("高", "P_HIGH")])

    def test_large_nonplan_sale_is_high(self):
        out = alerts.grade_form4([tx(shares=100001, price=1.0)], TH)
        self.assertEqual(rules(out), [("高", "S_NONPLAN_LARGE")])
        out = alerts.grade_form4([tx(shares=10, price=1000001.0)], TH)  # > $10M
        self.assertEqual(rules(out), [("高", "S_NONPLAN_LARGE")])

    def test_large_plan_and_stc_sales_are_mid(self):
        out = alerts.grade_form4([tx(shares=200000, price=1.0, plan=True, acc="A"),
                                  tx(shares=200000, price=1.0, stc=True, acc="B")], TH)
        self.assertEqual(rules(out), [("中", "S_PLAN_LARGE"), ("中", "S_STC_LARGE")])

    def test_small_sale_and_other_codes_ignored(self):
        out = alerts.grade_form4([tx(shares=100000, price=99.0),            # exactly at share limit, < $10M
                                  tx(code="F", shares=10 ** 6, acc="B"),
                                  tx(code="M", shares=10 ** 6, acc="C"),
                                  tx(shares=10 ** 6, derivative=True, acc="D")], TH)
        self.assertEqual(out, [])

    def test_rows_aggregated_per_filing(self):
        rows = [tx(shares=60000, price=1.0, line="N1"), tx(shares=60000, price=1.0, line="N2",
                                                           trade_date="2026-12-05")]
        out = alerts.grade_form4(rows, TH)
        self.assertEqual(len(out), 1)
        a = out[0]
        self.assertEqual((a["level"], a["shares"], a["rows"]), ("高", 120000, 2))
        self.assertEqual((a["trade_date"], a["trade_date_end"]), ("2026-12-04", "2026-12-05"))
        # plan and non-plan rows in one filing are graded separately
        rows.append(tx(shares=500000, price=1.0, plan=True, line="N3"))
        self.assertEqual(rules(alerts.grade_form4(rows, TH)), [("中", "S_PLAN_LARGE"), ("高", "S_NONPLAN_LARGE")])

    def test_restated_amendment_dropped(self):
        orig = tx(code="P", shares=50000, price=10.0, acc="A")
        amend = tx(code="P", shares=50000, price=10.0, acc="B", form="4/A")
        self.assertEqual(len(alerts.grade_form4([orig, amend], TH)), 1)
        changed = tx(code="P", shares=60000, price=10.0, acc="C", form="4/A")
        out = alerts.grade_form4([orig, changed], TH)
        self.assertEqual(len(out), 2)
        self.assertIn("修正申报", [a for a in out if a["accession"] == "C"][0]["action"])

    def test_form144_new_and_stale(self):
        today = NOW.date()
        out = alerts.grade_form144([f144(acc="new", value=5e6)], TH, CFG, today)
        self.assertEqual(rules(out), [("中", "F144_NEW")])
        self.assertIn("未匹配", out[0]["reason"])
        # filed Mon 11-30; +5 trading days = Mon 12-07 <= today -> stale escalation
        out = alerts.grade_form144([f144(acc="old", value=2e7, filed="2026-11-30")], TH, CFG, today)
        self.assertEqual(rules(out), [("中", "F144_NEW"), ("高", "F144_STALE")])
        stale = [a for a in out if a["rule"] == "F144_STALE"][0]
        self.assertEqual(stale["event_utc"], "2026-12-07T00:00:00Z")
        # filed Wed 12-02: stale on Wed 12-09 (weekend skipped) -> not yet
        self.assertEqual(rules(alerts.grade_form144([f144(value=2e7, filed="2026-12-02")], TH, CFG, today)),
                         [("中", "F144_NEW")])
        # small or matched notices never escalate
        self.assertEqual(rules(alerts.grade_form144([f144(value=1e3, filed="2026-11-01"),
                                                     f144(acc="m", value=2e7, filed="2026-11-01", matched=True)],
                                                    TH, CFG, today)), [("中", "F144_NEW")] * 2)
        self.assertIn("已有对应", alerts.grade_form144([f144(matched=True)], TH, CFG, today)[0]["reason"])

    def test_form144_min_value_config(self):
        cfg = json.loads(json.dumps(CFG))
        cfg["form144_new_min_value"] = 100000
        self.assertEqual(alerts.grade_form144([f144(value=5e4)], TH, cfg, NOW.date()), [])

    def test_trading_days(self):
        self.assertEqual(alerts.add_trading_days(dt.date(2026, 12, 4), 1), dt.date(2026, 12, 7))  # Fri -> Mon
        self.assertEqual(alerts.add_trading_days(dt.date(2026, 12, 7), 5), dt.date(2026, 12, 14))

    def test_role_translation(self):
        self.assertEqual(alerts.rel_zh("Officer, Director"), "高管/董事")
        self.assertEqual(alerts.rel_zh("Member of immediate family of any of the foregoing"),
                         "Member of immediate family of any of the foregoing")


class TestRealFixtures(unittest.TestCase):
    """Parsed real Form 4 / 144 fixtures flow through grading."""

    def _load(self, name):
        with open(os.path.join(FIX, name), encoding="utf-8") as fh:
            return fh.read()

    def _filing(self, acc, form, filed):
        return {"accessionNumber": acc, "filingDate": filed, "acceptanceDateTime": filed + "T21:00:00.000Z",
                "form": form, "primaryDocument": "xslF345X05/doc.xml", "reportDate": ""}

    def test_cohr_purchase(self):
        p = parse.parse_form4(self._load("form4_cohr_purchase.xml"))
        rows = fetch.form4_records("COHR", 820318, "COHERENT", self._filing("0000000000-26-000009", "4", "2026-12-07"), p)
        out = alerts.grade_form4(rows, TH)
        self.assertTrue(out)
        self.assertTrue(all(a["code"] == "P" for a in out))

    def test_teter_144_matched_is_mid_only(self):
        p4 = parse.parse_form4(self._load("form4_nvda_teter_10b51_footnote.xml"))
        rows = fetch.form4_records("NVDA", 1045810, "NVIDIA", self._filing("0001696841-26-000016", "4", "2026-11-20"), p4)
        p144 = parse.parse_form144(self._load("form144_nvda_teter.xml"))
        f = fetch.form144_record("NVDA", 1045810, "NVIDIA", self._filing("0001921094-26-001223", "144", "2026-11-19"), p144)
        match_form144([f], rows)
        out = alerts.grade_form144([f], TH, CFG, NOW.date())
        self.assertEqual(rules(out), [("中", "F144_NEW")])


class TestNewDetection(unittest.TestCase):
    def _data(self):
        return ([tx(code="P", shares=20000, price=10.0, acc="recent", accepted="2026-12-07T21:00:00Z"),
                 tx(code="P", shares=20000, price=10.0, acc="old", filed="2026-11-25",
                    accepted="2026-11-25T21:00:00Z"),
                 tx(code="P", shares=20000, price=10.0, acc="ancient", filed="2026-06-01",
                    accepted="2026-06-01T21:00:00Z")],
                [f144(acc="f-recent")])

    def test_first_run_uses_short_lookback(self):
        t, f = self._data()
        res = alerts.evaluate(t, f, {"notified": {}}, CFG, NOW)
        self.assertTrue(res["first_run"])
        self.assertEqual(res["lookback_days"], 3)
        self.assertEqual({a["accession"] for a in res["new"]}, {"recent", "f-recent"})
        self.assertEqual(len(res["all"]), 4)
        self.assertEqual({a["accession"] for a in res["current"]}, {"recent", "old", "f-recent"})  # 14 days

    def test_state_suppresses_repeats_and_later_runs_use_longer_lookback(self):
        t, f = self._data()
        res = alerts.evaluate(t, f, {"notified": {}}, CFG, NOW)
        st = alerts.updated_state({"notified": {}}, res["new"], NOW, CFG["state_retention_days"])
        self.assertEqual(len(st["notified"]), 2)
        res2 = alerts.evaluate(t, f, st, CFG, NOW)
        self.assertFalse(res2["first_run"])
        # 'old' (13 days) is outside lookback_days=10, 'ancient' too; the rest already notified
        self.assertEqual(res2["new"], [])
        later = NOW + dt.timedelta(hours=2)
        t.append(tx(code="P", shares=1, price=1.0, acc="brand-new", accepted="2026-12-08T07:00:00Z"))
        res3 = alerts.evaluate(t, f, st, CFG, later)
        self.assertEqual([a["accession"] for a in res3["new"]], ["brand-new"])
        self.assertTrue([a for a in res3["current"] if a["accession"] == "brand-new"][0]["new"])

    def test_state_pruning(self):
        st = {"notified": {"x": "2024-01-01", "y": "2026-12-01"}}
        self.assertEqual(set(alerts.updated_state(st, [], NOW, 400)["notified"]), {"y"})

    def test_stale_supersedes_new_144_in_current(self):
        f = [f144(acc="s", value=2e7, filed="2026-11-30", accepted="2026-11-30T21:00:00Z")]
        res = alerts.evaluate([], f, {"notified": {}}, CFG, NOW)
        self.assertEqual([a["rule"] for a in res["current"]], ["F144_STALE"])

    def test_sorting_high_first_then_newest(self):
        t = [tx(code="P", shares=1, price=1.0, acc="mid-newest", accepted="2026-12-08T05:00:00Z"),
             tx(code="P", shares=10 ** 5, price=10.0, acc="hi-older", accepted="2026-12-07T05:00:00Z"),
             tx(code="P", shares=10 ** 5, price=10.0, acc="hi-newer", accepted="2026-12-07T09:00:00Z")]
        res = alerts.evaluate(t, [], {"notified": {}}, CFG, NOW)
        self.assertEqual([a["accession"] for a in res["new"]], ["hi-newer", "hi-older", "mid-newest"])


class TestIssueBody(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(alerts.render_issue_body([], NOW, CFG, True, 3), "")

    def test_table_and_sgt(self):
        t = [tx(code="P", shares=20000, price=10.0, insider="Pipe | Name", accepted="2026-12-07T21:00:00Z")]
        res = alerts.evaluate(t, [f144()], {"notified": {}}, CFG, NOW)
        body = alerts.render_issue_body(res["new"], NOW, CFG, res["first_run"], res["lookback_days"])
        self.assertIn("| 级别 | Ticker | 人 / 角色 | 动作 | 股数 | 金额 | 10b5-1 | 日期 (SGT) | 链接 |", body)
        self.assertIn("**[高]** | NVDA", body)
        self.assertIn("2026-12-08 05:00", body)                 # 21:00Z -> 05:00 SGT next day
        self.assertIn("2026-12-08 14:00:00 SGT (UTC+8)", body)  # header time
        self.assertIn("Pipe \\| Name", body)
        self.assertIn("[EDGAR](https://www.sec.gov/x/", body)
        self.assertIn("$200,000", body)
        self.assertIn("20,000", body)
        self.assertIn("首次运行", body)
        self.assertIn("非投资建议", body)
        table = [l for l in body.splitlines() if l.startswith("| ") and "---" not in l]
        self.assertEqual(len(table), 3)  # header + 2 rows
        self.assertTrue(all(l.count(" | ") == 8 for l in table))

    def test_overflow_cap(self):
        cfg = json.loads(json.dumps(CFG))
        cfg["max_issue_rows"] = 5
        t = [tx(code="P", shares=1, price=1.0, acc="A%02d" % i) for i in range(12)]
        res = alerts.evaluate(t, [], {"notified": {}}, cfg, NOW)
        body = alerts.render_issue_body(res["new"], NOW, cfg, False, 10, site_url="https://example.invalid/")
        rows = [l for l in body.splitlines() if l.startswith("| [中]")]
        self.assertEqual(len(rows), 5)
        self.assertIn("另有 **7** 条", body)
        self.assertIn("(https://example.invalid/)", body)
        self.assertIn("[中] 12", body)
        self.assertNotIn("首次运行", body)

    def test_current_doc_shape_matches_site(self):
        res = alerts.evaluate([tx(code="P", shares=20000, price=10.0)], [f144()], {"notified": {}}, CFG, NOW)
        doc = alerts.current_doc(res, NOW, CFG)
        self.assertEqual(doc["counts"], {"high": 1, "mid": 1, "new": 2})
        a = doc["alerts"][0]
        for k in ("level", "ticker", "insider", "role", "action", "reason", "shares", "amount", "is_10b5_1",
                  "accepted_utc", "url", "code", "new"):
            self.assertIn(k, a)
        self.assertEqual(a["level"], "高")


class TestCLI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.data = os.path.join(self.tmp, "data")
        os.makedirs(self.data)
        now = dt.datetime.now(UTC).replace(microsecond=0)
        acc_t = (now - dt.timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        fetch.write_json(os.path.join(self.data, "transactions.json"),
                         {"generated_utc": acc_t, "transactions": [tx(code="P", shares=20000, price=10.0,
                                                                      accepted=acc_t, filed=acc_t[:10])]})
        fetch.write_json(os.path.join(self.data, "form144.json"), {"generated_utc": acc_t, "form144": []})
        self.out = os.path.join(self.tmp, "issue_body.md")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def _run(self, *flags):
        ap = argparse.Namespace(data_dir=self.data, config=os.path.join(self.tmp, "none.json"), out=self.out,
                                site_url="", quiet=True, dry_run="--dry-run" in flags,
                                write_state="--write-state" in flags)
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = alerts.run(ap)
        return rc, buf.getvalue()

    def test_modes(self):
        state = os.path.join(self.data, "alert_state.json")
        cur = os.path.join(self.data, "alerts_current.json")
        rc, out = self._run("--dry-run")
        self.assertEqual(rc, 0)
        self.assertIn("**[高]**", out)
        self.assertFalse(os.path.exists(self.out) or os.path.exists(state) or os.path.exists(cur))

        self._run()  # default: outputs, no state
        self.assertTrue(os.path.exists(self.out) and os.path.exists(cur))
        self.assertFalse(os.path.exists(state))

        self._run("--write-state")
        with open(state) as fh:
            self.assertEqual(len(json.load(fh)["notified"]), 1)
        self._run("--write-state")  # nothing new -> body removed, current list kept
        self.assertFalse(os.path.exists(self.out))
        with open(cur) as fh:
            doc = json.load(fh)
        self.assertEqual(len(doc["alerts"]), 1)
        self.assertFalse(doc["alerts"][0]["new"])
        rc, out = self._run("--dry-run")
        self.assertIn("没有新的", out)

    def test_missing_data(self):
        os.remove(os.path.join(self.data, "form144.json"))
        with redirect_stdout(io.StringIO()):
            import contextlib
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(self._run()[0], 1)

    def test_argparse_wiring(self):
        r = subprocess.run([sys.executable, "-m", "insider", "alerts", "--dry-run", "--write-state"],
                           capture_output=True, text=True, cwd=os.path.dirname(FIX) + "/..")
        self.assertNotEqual(r.returncode, 0)  # mutually exclusive
        self.assertIn("not allowed", r.stderr)


@unittest.skipUnless(shutil.which("git"), "git not installed")
class TestChanged(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cwd = os.getcwd()
        os.chdir(self.tmp)
        g = lambda *a: subprocess.run(["git", *a], check=True, capture_output=True)
        g("init", "-q")
        g("config", "user.email", "t@example.invalid")
        g("config", "user.name", "t")
        os.makedirs("data")
        self._w({"generated_utc": "2026-12-08T00:00:00Z", "counts": {"http_requests": 5, "n": 1}})
        g("add", ".")
        g("commit", "-qm", "init")

    def tearDown(self):
        os.chdir(self.cwd)
        shutil.rmtree(self.tmp)

    def _w(self, obj, name="data/meta.json"):
        with open(name, "w") as fh:
            json.dump(obj, fh)

    def _changed(self):
        with redirect_stdout(io.StringIO()):
            return changes.run(argparse.Namespace(paths=["data"], quiet=True))

    def test_volatile_only_is_not_substantive(self):
        self.assertEqual(self._changed(), 1)  # clean tree
        self._w({"generated_utc": "2026-12-09T00:00:00Z", "counts": {"http_requests": 99, "n": 1}})
        self.assertEqual(self._changed(), 1)
        self._w({"generated_utc": "2026-12-09T00:00:00Z", "counts": {"http_requests": 99, "n": 2}})
        self.assertEqual(self._changed(), 0)

    def test_new_file_is_substantive(self):
        self._w({"a": 1}, "data/alert_state.json")
        self.assertEqual(self._changed(), 0)


if __name__ == "__main__":
    unittest.main()
