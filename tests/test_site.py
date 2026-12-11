import datetime as dt
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

from insider import cli, site

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 12, 8, 6, 30, tzinfo=UTC)


def tx(acc, filed, code="S", shares=1000.0, price=10.0, insider="Doe John", plan=False, **kw):
    t = {
        "ticker": "NVDA", "cik": 1045810, "form": "4", "accession": acc, "filed": filed,
        "accepted_utc": filed + "T21:00:00Z",
        "url": site.edgar_index_url(1045810, acc), "id": acc + "#N0", "insider": insider,
        "role_label": "高管(CFO)", "trade_date": filed, "code": code, "shares": shares, "price": price,
        "amount": None if price is None else shares * price, "acq_disp": "D" if code == "S" else "A",
        "is_10b5_1": plan, "sell_to_cover": False, "derivative": False, "equity_swap": False,
        "security": "Common Stock", "shares_after": 5000.0, "ownership": "D", "plan_adopted": "",
        "footnotes": "x" * 300,
    }
    t.update(kw)
    return t


SAMPLE_TX = [
    tx("0001045810-26-000001", "2026-12-07", plan=True, plan_adopted="March 1, 2026"),
    tx("0001045810-26-000001", "2026-12-07", shares=200000.0, plan=True, plan_adopted="March 1, 2026"),
    tx("0001045810-26-000002", "2026-11-01", code="P", shares=5000.0, price=30.5, insider="Roe Jane"),
    tx("0001045810-26-000003", "2026-03-02", code="M", price=None, derivative=True, ownership="I-By Trust"),
    tx("0001045810-26-000004", "2026-09-09", code="F", sell_to_cover=True),  # exactly at the 90-day cutoff
]

META = {
    "generated_utc": "2026-12-08T06:08:35Z", "generated_sgt": "2026-12-08 14:08:35 SGT (UTC+8)",
    "range": {"filed_from": "2025-12-08", "filed_to": "2026-12-08", "days": 365},
    "tickers": ["NVDA", "ARM"], "counts": {"transactions": 5}, "failed_tickers": [],
}

F144 = [{
    "ticker": "NVDA", "issuer": "NVIDIA CORP", "cik": 1045810, "form": "144", "accession": "0001921094-26-001293",
    "filed": "2026-12-07", "accepted_utc": "2026-12-07T21:43:21Z", "accepted_sgt": "…",
    "url": "https://www.sec.gov/Archives/edgar/data/1045810/000192109426001293/0001921094-26-001293-index.htm",
    "xml_url": "https://www.sec.gov/x.xml", "id": "x", "issuer_cik": "1045810", "issuer_name": "NVIDIA CORP",
    "insider": "Dabiri John", "relationship": "Director", "shares": 439.0, "value": 56947.0,
    "is_10b5_1": True, "sold_past_3m": [{"date": "2026-09-08", "shares": 100.0, "proceeds": 1.0},
                                        {"date": "2026-10-08", "shares": 50.0, "proceeds": 1.0}],
    "matched": False, "match_ratio": 0.0, "matched_shares": 0.0, "matched_accessions": [],
}]

PLANS = {"version": 5, "note": "n", "tickers": {
    "NVDA": {"status": "已抽取", "plans": [{"person": "A", "state": "现行"}],
             "reports": [{"accession": "a", "form": "10-Q", "filed": "2026-11-01", "url": "u",
                          "status": "已抽取", "section_excerpt": "y" * 5000}]},
    "ARM": {"status": "不适用(外国私人发行人)", "plans": [], "reports": []},
}}


class TestSlim(unittest.TestCase):
    def test_roundtrip_preserves_displayed_fields(self):
        slim = site.slim_transactions(SAMPLE_TX, "recent")
        back = site.expand_transactions(slim)
        self.assertEqual(len(back), len(SAMPLE_TX))
        keys = ("ticker", "cik", "form", "accession", "filed", "accepted_utc", "insider", "role_label", "url",
                "trade_date", "code", "shares", "price", "amount", "acq_disp", "is_10b5_1", "sell_to_cover",
                "derivative", "equity_swap", "security", "shares_after", "ownership", "plan_adopted")
        for a, b in zip(SAMPLE_TX, back):
            for k in keys:
                self.assertEqual(a[k], b[k], k)

    def test_filings_and_strings_deduplicated(self):
        slim = site.slim_transactions(SAMPLE_TX)
        self.assertEqual(len(slim["f"]), 4)            # two rows share accession ...-000001
        self.assertEqual(slim["s"].count("Common Stock"), 1)
        self.assertEqual(slim["s"][0], "")

    def test_flags_and_numbers(self):
        slim = site.slim_transactions(SAMPLE_TX)
        r0 = slim["r"][0]
        self.assertEqual(r0[7] & site.F_10B51, site.F_10B51)
        self.assertIsInstance(r0[3], int)              # 1000.0 -> 1000
        self.assertEqual(slim["r"][2][4], 30.5)
        self.assertIsNone(slim["r"][3][4])
        self.assertTrue(slim["r"][3][7] & site.F_DERIV)
        self.assertTrue(slim["r"][4][7] & site.F_STC)

    def test_footnotes_dropped_and_smaller(self):
        slim = site.slim_transactions(SAMPLE_TX)
        self.assertNotIn("xxxxx", json.dumps(slim))
        self.assertLess(len(json.dumps(slim)), len(json.dumps(SAMPLE_TX)) / 2)

    def test_split_recent_boundary(self):
        recent, older, cutoff = site.split_recent(SAMPLE_TX, dt.date(2026, 12, 8), 90)
        self.assertEqual(cutoff, "2026-09-09")
        self.assertEqual(len(recent), 4)               # cutoff day itself is recent
        self.assertEqual([t["filed"] for t in older], ["2026-03-02"])

    def test_slim_form144_and_plans(self):
        f = site.slim_form144(F144[0])
        self.assertNotIn("sold_past_3m", f)
        self.assertNotIn("xml_url", f)
        self.assertEqual((f["sold_past_3m_n"], f["sold_past_3m_shares"]), (2, 150))
        self.assertIn("matched", f)
        p = site.slim_plans(PLANS)
        self.assertNotIn("section_excerpt", p["tickers"]["NVDA"]["reports"][0])
        self.assertEqual(p["tickers"]["NVDA"]["reports"][0]["url"], "u")
        self.assertIn("section_excerpt", PLANS["tickers"]["NVDA"]["reports"][0])  # input untouched


class TestGenerate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.data = os.path.join(self.tmp, "data")
        self.out = os.path.join(self.tmp, "docs")
        os.makedirs(self.data)
        self._w("meta.json", META)
        self._w("transactions.json", {"generated_utc": META["generated_utc"], "transactions": SAMPLE_TX})
        self._w("form144.json", {"generated_utc": META["generated_utc"], "form144": F144})
        self._w("summary.json", {"tickers": [{"ticker": "NVDA"}]})
        self._w("plans.json", PLANS)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def _w(self, name, obj, d=None):
        with open(os.path.join(d or self.data, name), "w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False)

    def _r(self, name):
        with open(os.path.join(self.out, "data", name), encoding="utf-8") as fh:
            return json.load(fh)

    def gen(self, **kw):
        return site.generate(self.data, self.out, config_path=os.path.join(self.tmp, "nope.json"), now=NOW, **kw)

    def test_outputs_and_manifest(self):
        s = self.gen()
        for f in ("index.html", ".nojekyll"):
            self.assertTrue(os.path.exists(os.path.join(self.out, f)), f)
        m = self._r("site.json")
        self.assertEqual(m, s)
        self.assertEqual(m["recent_cutoff"], "2026-09-09")
        self.assertEqual(m["counts"], {"tx_recent": 4, "tx_older": 1, "form144": 1})
        self.assertEqual(m["site_generated_sgt"], "2026-12-08 14:30:00 SGT (UTC+8)")
        self.assertEqual(m["thresholds"], site.DEFAULT_THRESHOLDS)
        self.assertEqual(m["code_desc"]["S"], "公开市场卖出")
        for name in m["files"].values():
            self.assertTrue(os.path.exists(os.path.join(self.out, "data", name)), name)
        self.assertNotIn("alerts", m["files"])
        self.assertFalse(os.path.exists(os.path.join(self.out, "data", "alerts_current.json")))
        self.assertEqual(self._r("meta.json"), META)
        self.assertEqual(self._r("tx_older.json")["part"], "older")

    def test_recent_sorted_newest_first(self):
        self.gen()
        recent = site.expand_transactions(self._r("tx_recent.json"))
        filed = [t["filed"] for t in recent]
        self.assertEqual(filed, sorted(filed, reverse=True))

    def test_alerts_copied_when_present_and_removed_when_gone(self):
        self._w("alerts_current.json", {"alerts": [{"level": "高", "ticker": "NVDA"}]})
        m = self.gen()
        self.assertEqual(m["files"]["alerts"], "alerts_current.json")
        self.assertEqual(self._r("alerts_current.json")["alerts"][0]["level"], "高")
        os.remove(os.path.join(self.data, "alerts_current.json"))
        m = self.gen()
        self.assertNotIn("alerts", m["files"])
        self.assertFalse(os.path.exists(os.path.join(self.out, "data", "alerts_current.json")))

    def test_missing_plans_is_graceful(self):
        os.remove(os.path.join(self.data, "plans.json"))
        m = self.gen()
        self.assertNotIn("plans", m["files"])

    def test_missing_meta_raises(self):
        os.remove(os.path.join(self.data, "meta.json"))
        with self.assertRaises(FileNotFoundError):
            self.gen()

    def test_thresholds_from_config(self):
        cfg = os.path.join(self.tmp, "alerts.json")
        with open(cfg, "w") as fh:
            json.dump({"thresholds": {"large_sell_shares": 5, "large_sell_amount": "bad"}}, fh)
        self.assertEqual(site.load_thresholds(cfg)["large_sell_shares"], 5)
        self.assertEqual(site.load_thresholds(cfg)["large_sell_amount"], 10000000)
        with open(cfg, "w") as fh:
            json.dump({"purchase_amount_high": 1}, fh)  # flat layout also accepted
        self.assertEqual(site.load_thresholds(cfg)["purchase_amount_high"], 1)
        self.assertEqual(site.load_thresholds(os.path.join(self.tmp, "missing.json")), site.DEFAULT_THRESHOLDS)

    def test_html_self_contained(self):
        self.gen()
        with open(os.path.join(self.out, "index.html"), encoding="utf-8") as fh:
            html = fh.read()
        self.assertIn('lang="zh-CN"', html)
        self.assertIn("SGT", html)
        self.assertIn("非投资建议", html)
        self.assertIn("SEC EDGAR", html)
        self.assertNotIn("/*__CSS__*/", html)
        self.assertNotIn("/*__JS__*/", html)
        # no external scripts / stylesheets / fonts
        self.assertIsNone(re.search(r"<script[^>]+src=", html))
        self.assertIsNone(re.search(r"<link[^>]+stylesheet", html))
        self.assertNotIn("@import", html)
        self.assertEqual(html.count("<script>"), 1)
        self.assertEqual(html.count("</script>"), 1)
        for tab in ("tab-tx", "tab-f144", "tab-sum", "tab-plans", "tab-alerts"):
            self.assertIn('id="%s"' % tab, html)

    def test_primer_explains_filing_types(self):
        self.gen()
        with open(os.path.join(self.out, "index.html"), encoding="utf-8") as fh:
            html = fh.read()
        # Collapsed by default so the card stays visible without pushing the table down.
        self.assertIn('<details class="primer" id="primer">', html)
        self.assertNotIn('<details class="primer" id="primer" open', html)
        for phrase in (
            "小白速读：申报品种说明",
            "2 个工作日",
            "已经发生",
            "5,000 股或 $50,000",
            "不等于已经卖出",
            "sell-to-cover",
            "不是从二级市场买来的",
            "不经过公开市场",
            "一句话看信号",
            "非 10b5-1 的公开市场主动卖出",
            "信号较弱",
            "通常偏积极",
        ):
            self.assertIn(phrase, html, phrase)
        # Primer sits above every tab panel, not inside one of them.
        self.assertLess(html.index('id="primer"'), html.index('id="tab-tx"'))

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_inline_js_parses(self):
        self.gen()
        with open(os.path.join(self.out, "index.html"), encoding="utf-8") as fh:
            html = fh.read()
        js = html.split("<script>", 1)[1].split("</script>", 1)[0]
        path = os.path.join(self.tmp, "app.js")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(js)
        r = subprocess.run(["node", "--check", path], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_cli(self):
        rc = cli.main(["site", "--data-dir", self.data, "--out-dir", self.out, "--recent-days", "30",
                       "--config", os.path.join(self.tmp, "nope.json"), "-q"])
        self.assertEqual(rc, 0)
        self.assertEqual(self._r("site.json")["recent_days"], 30)
        os.remove(os.path.join(self.data, "meta.json"))
        rc = cli.main(["site", "--data-dir", self.data, "--out-dir", self.out, "-q"])
        self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()


class TestLineNo(unittest.TestCase):
    def test_line_no_document_order(self):
        from insider.site import line_no
        self.assertEqual(line_no({"line": "N0"}), 0)
        self.assertEqual(line_no({"line": "N10"}), 10)
        self.assertEqual(line_no({"line": "D2"}), 100002)
        self.assertIsNone(line_no({"line": ""}))
        self.assertIsNone(line_no({}))

    def test_slim_has_line_no_column(self):
        from insider import site
        self.assertEqual(site.TX_COLS[-1], "line_no")
