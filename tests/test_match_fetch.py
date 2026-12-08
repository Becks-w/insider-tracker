import datetime as dt
import io
import os
import tempfile
import unittest
import urllib.error

from insider import edgar, fetch, parse, plans
from insider.match import match_form144

FIX = os.path.join(os.path.dirname(__file__), "fixtures")


def load(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as fh:
        return fh.read()


def filing(acc, form, filed):
    return {"accessionNumber": acc, "filingDate": filed, "acceptanceDateTime": filed + "T21:00:00.000Z",
            "form": form, "primaryDocument": "xslF345X05/doc.xml", "reportDate": ""}


def teter_rows(filed="2026-11-20"):
    p = parse.parse_form4(load("form4_nvda_teter_10b51_footnote.xml"))
    return fetch.form4_records("NVDA", 1045810, "NVIDIA CORP", filing("0001696841-26-000016", "4", filed), p)


def teter_144(filed="2026-11-19"):
    p = parse.parse_form144(load("form144_nvda_teter.xml"))
    return fetch.form144_record("NVDA", 1045810, "NVIDIA CORP", filing("0001921094-26-001223", "144", filed), p)


class TestMatch(unittest.TestCase):
    def test_matched(self):
        f = teter_144()
        match_form144([f], teter_rows())
        self.assertTrue(f["matched"])
        self.assertEqual(f["matched_shares"], 30000.0)
        self.assertEqual(f["match_ratio"], 1.0)
        self.assertEqual(f["matched_accessions"], ["0001696841-26-000016"])

    def test_form4_filed_before_144_not_matched(self):
        f = teter_144(filed="2026-11-21")
        match_form144([f], teter_rows(filed="2026-11-20"))
        self.assertFalse(f["matched"])

    def test_other_person_not_matched(self):
        f = teter_144()
        f["filer_cik"] = "999"
        f["insider"] = "Colette Kress"
        match_form144([f], teter_rows())
        self.assertFalse(f["matched"])
        self.assertEqual(f["matched_shares"], 0)

    def test_name_fallback_and_partial(self):
        f = teter_144()
        f["filer_cik"] = ""
        f["insider"] = "Timothy S. Teter"
        f["shares"] = 100000.0  # only 30% sold so far -> not "大致吻合"
        match_form144([f], teter_rows())
        self.assertFalse(f["matched"])
        self.assertAlmostEqual(f["match_ratio"], 0.3)

    def test_too_late_not_matched(self):
        f = teter_144(filed="2026-06-01")
        match_form144([f], teter_rows())
        self.assertFalse(f["matched"])

    def test_two_notices_split_by_ownership(self):
        a, b = teter_144(), teter_144()
        b["accession"] = b["id"] = "x-2"
        b["insider"] = "Some Other Family Trust"
        a["insider"] = "Horne Teter Family Living Trust"
        rows = teter_rows()
        for r in rows:
            r["ownership"] = "I-By The Horne Teter Family Living Trust"
        match_form144([a, b], rows)
        self.assertTrue(a["matched"])
        self.assertFalse(b["matched"])


class TestSummary(unittest.TestCase):
    def test_summary_and_dedupe(self):
        rows = teter_rows()
        amended = [dict(r, form="4/A", accession="amend") for r in rows]
        f = teter_144()
        match_form144([f], rows)
        info = {"cik": 1045810, "issuer": "NVIDIA CORP", "status": fetch.STATUS_OK}
        s = fetch.build_summary("NVDA", info, rows + amended, [f], dt.date(2026, 12, 8))
        self.assertEqual(s["s_shares_12m"], 30000.0)       # 4/A duplicates not double counted
        self.assertEqual(s["s_10b5_1_shares_12m"], 30000.0)
        self.assertEqual(s["form144_shares_12m"], 30000.0)
        self.assertEqual(s["form144_unmatched_12m"], 0)
        self.assertEqual(s["last_filing"]["filed"], "2026-11-20")

    def test_status(self):
        info = {"fpi": True, "first_filing": "2023-08-21"}
        self.assertEqual(fetch.decide_status(info, [], [], "2025-12-08")[0], fetch.STATUS_FPI)
        info = {"fpi": False, "first_filing": "2026-11-19"}
        self.assertEqual(fetch.decide_status(info, [], [], "2025-12-08")[0], fetch.STATUS_NONE)
        info = {"fpi": False, "first_filing": "2010-01-01"}
        self.assertEqual(fetch.decide_status(info, [], [], "2025-12-08")[0], fetch.STATUS_EMPTY)

    def test_record_fields(self):
        r = teter_rows()[0]
        self.assertEqual(r["url"], "https://www.sec.gov/Archives/edgar/data/1045810/000169684126000016/"
                                   "0001696841-26-000016-index.htm")
        self.assertEqual(r["accepted_utc"], "2026-11-20T21:00:00Z")
        self.assertNotIn("accepted_sgt", r)  # derived in the UI; keeps transactions.json small
        self.assertFalse(r["sell_to_cover"])
        f = teter_144()
        self.assertEqual(f["accepted_sgt"], "2026-11-20 05:00:00 SGT (UTC+8)")
        self.assertEqual(r["id"], "0001696841-26-000016#N0")


class FakeResp(io.BytesIO):
    headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class TestEdgarClient(unittest.TestCase):
    def test_user_agent_required(self):
        old = os.environ.pop("SEC_USER_AGENT", None)
        try:
            with self.assertRaises(edgar.EdgarError):
                edgar.user_agent_from_env()
        finally:
            if old is not None:
                os.environ["SEC_USER_AGENT"] = old

    def test_rate_limiter(self):
        t = [0.0]
        slept = []

        def sleep(d):
            slept.append(d)
            t[0] += d
        lim = edgar.RateLimiter(0.12, clock=lambda: t[0], sleep=sleep)
        lim.wait(); lim.wait(); t[0] += 0.05; lim.wait()
        self.assertAlmostEqual(slept[0], 0.12)
        self.assertAlmostEqual(slept[1], 0.07)

    def test_retry_then_cache(self):
        calls = []

        def opener(req, timeout):
            calls.append(req.get_header("User-agent"))
            if len(calls) == 1:
                raise urllib.error.HTTPError(req.full_url, 429, "slow down", {"Retry-After": "0"}, None)
            return FakeResp(b"hello")
        with tempfile.TemporaryDirectory() as d:
            c = edgar.EdgarClient("Test agent test@example.com", cache_dir=d, opener=opener,
                                  limiter=edgar.RateLimiter(0))
            self.assertEqual(c.get("https://www.sec.gov/x", "doc_x"), "hello")
            self.assertEqual(c.get("https://www.sec.gov/x", "doc_x"), "hello")  # cached
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[0], "Test agent test@example.com")

    def test_404_is_none(self):
        def opener(req, timeout):
            raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, None)
        with tempfile.TemporaryDirectory() as d:
            c = edgar.EdgarClient("ua", cache_dir=d, opener=opener, limiter=edgar.RateLimiter(0))
            self.assertIsNone(c.get("https://www.sec.gov/y", "doc_y"))


class TestPlansExtraction(unittest.TestCase):
    TABLE = ("Item 5. Other Information The following members of our Board of Directors and/or officers adopted, "
             "modified, or terminated a trading arrangement that is intended to satisfy the affirmative defense "
             "conditions of Rule 10b5-1(c), or a Rule 10b5-1 Trading Arrangement: Name Title of Director or Officer "
             "Action Date Total Shares of Common Stock to be Sold Expiration Date Tench Coxe Director Adoption "
             "3/19/2026 8,000,000 * 10/30/2027 Colette M. Kress Executive Vice President and Chief Financial Officer "
             "Termination 4/10/2026 500,000 ** N/A * The Rule 10b5-1 Trading Arrangement is solely for gifts. "
             "Item 6. Exhibits 31.1 Certification")
    ALAB = ("Item 5. Other Information Insider Adoption or Termination of Trading Arrangements ... as described in "
            "the table below: Name Title Action Date Adopted Character of Trading Arrangement (1) Aggregate Number of "
            "Shares Expiration Date (2) Jitendra Mohan (4) CEO, Director Adoption 12/1/2025 Rule 10b5-1 Trading "
            "Arrangement 900,000 (5) 3/16/2027 Jack Lazar Director Adoption 12/2/2025 Rule 10b5-1 Trading "
            "Arrangement 20,000 3/3/2027 (1) Except as indicated by footnote. Item 6. Exhibits.")
    PROSE = ("Item 5. Other Information Rule 10b5-1 Trading Arrangements On August 14, 2026, Jane Q. Doe, our Chief "
             "Financial Officer, adopted a Rule 10b5-1 trading arrangement providing for the sale of up to 120,000 "
             "shares of our common stock until December 31, 2027. Item 6. Exhibits")

    def test_table_nvda_style(self):
        sec = plans.find_section(self.TABLE)
        ps = plans.extract_plans(sec)
        self.assertEqual([(p["person"], p["action"], p["date"], p["max_shares"], p["expiry"]) for p in ps], [
            ("Tench Coxe", "采纳", "2026-03-19", 8000000, "2027-10-30"),
            ("Colette M. Kress", "终止", "2026-04-10", 500000, ""),
        ])

    def test_table_alab_style(self):
        ps = plans.extract_plans(plans.find_section(self.ALAB))
        self.assertEqual([(p["person"], p["role"], p["max_shares"], p["expiry"]) for p in ps], [
            ("Jitendra Mohan", "CEO, Director", 900000, "2027-03-16"),
            ("Jack Lazar", "Director", 20000, "2027-03-03"),
        ])

    def test_prose(self):
        (p,) = plans.extract_plans(plans.find_section(self.PROSE))
        self.assertEqual((p["person"], p["action"], p["date"], p["max_shares"], p["expiry"]),
                         ("Jane Q. Doe", "采纳", "2026-08-14", 120000, "2027-12-31"))

    def test_to_iso(self):
        self.assertEqual(plans.to_iso("September 14, 2026"), "2026-09-14")
        self.assertEqual(plans.to_iso("Sept. 3, 2026"), "2026-09-03")
        self.assertEqual(plans.to_iso("5/22/2026"), "2026-05-22")

    def test_prose_date_before_name(self):
        sec = ("Item 5. Other Information Rule 10b5-1 Trading Plans On September 14, 2026 , Rajeeb Hazra , President, "
               "Chief Executive Officer and Director of the Company, entered into a pre-arranged written stock sale "
               "plan in accordance with Rule 10b5-1. The plan provides for the potential sale of up to 67,625 shares "
               "and terminates on December 31, 2027. Item 6. Exhibits")
        (p,) = plans.extract_plans(plans.find_section(sec))
        self.assertEqual((p["person"], p["date"], p["max_shares"], p["expiry"]),
                         ("Rajeeb Hazra", "2026-09-14", 67625, "2027-12-31"))

    def test_mark_active(self):
        ps = [
            {"person": "A B", "action": "采纳", "date": "2025-01-01", "expiry": "2026-01-01"},
            {"person": "Cat Dog", "action": "采纳", "date": "2025-12-18", "expiry": "2027-03-23"},
            {"person": "Cat Q. Dog", "action": "终止", "date": "2026-04-10", "expiry": ""},
            {"person": "E F", "action": "采纳", "date": "2026-05-01", "expiry": "2027-05-01"},
        ]
        plans.mark_active(ps, "2026-12-08")
        self.assertEqual([p["state"] for p in ps], ["已到期", "已终止", "已终止", "现行"])


if __name__ == "__main__":
    unittest.main()
