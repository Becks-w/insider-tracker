import os
import unittest

from insider import parse

FIX = os.path.join(os.path.dirname(__file__), "fixtures")


def load(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as fh:
        return fh.read()


class TestForm4(unittest.TestCase):
    def test_footnote_10b5_1_sale(self):
        p = parse.parse_form4(load("form4_nvda_teter_10b51_footnote.xml"))
        self.assertEqual(p["ticker"], "NVDA")
        self.assertEqual(p["issuer_cik"], "1045810")
        self.assertEqual(p["insider"], "Teter Timothy S.")
        self.assertEqual(p["insider_ciks"], ["1696841"])
        self.assertIn("officer", p["roles"])
        self.assertEqual(p["officer_title"], "EVP, General Counsel and Sec")
        r = p["rows"][0]
        self.assertEqual(r["code"], "S")
        self.assertEqual(r["direction"], "disposed")
        self.assertEqual(r["trade_date"], "2026-11-19")
        self.assertEqual(r["shares"], 1434.0)
        self.assertAlmostEqual(r["price"], 146.0298)
        self.assertAlmostEqual(r["amount"], round(1434 * 146.0298, 2))
        self.assertTrue(r["is_10b5_1"])
        self.assertEqual(r["plan_source"], "footnote")
        self.assertEqual(r["plan_adopted"], "May 22, 2026")
        sales = [x for x in p["rows"] if x["code"] == "S"]
        self.assertTrue(all(x["is_10b5_1"] for x in sales))
        self.assertEqual(sum(x["shares"] for x in sales), 30000.0)

    def test_non_plan_sale(self):
        p = parse.parse_form4(load("form4_nvda_stevens_nonplan.xml"))
        self.assertFalse(p["aff10b5one"])
        self.assertEqual(p["role_label"], "董事")
        self.assertEqual([r["code"] for r in p["rows"]], ["S", "S"])
        self.assertTrue(all(not r["is_10b5_1"] for r in p["rows"]))
        self.assertEqual(p["rows"][0]["shares"], 1356000.0)
        self.assertEqual(p["rows"][0]["ownership"], "I-By Trust")

    def test_checkbox_with_row_footnote(self):
        p = parse.parse_form4(load("form4_lrcx_checkbox.xml"))
        self.assertTrue(p["aff10b5one"])
        a, s = p["rows"]
        self.assertEqual((a["code"], a["direction"]), ("A", "acquired"))
        self.assertFalse(a["is_10b5_1"])  # the grant is not a plan sale
        self.assertEqual((s["code"], s["shares"], s["price"]), ("S", 16.0, 208.5))
        self.assertTrue(s["is_10b5_1"])
        self.assertEqual(s["plan_adopted"], "November 12, 2025")

    def test_checkbox_only(self):
        # same filing with the 10b5-1 footnote text removed: the checkbox alone must flag the sale
        xml = load("form4_lrcx_checkbox.xml").replace(
            "This transaction was effected pursuant to a Rule 10b5-1 trading plan", "Sold")
        p = parse.parse_form4(xml)
        a, s = p["rows"]
        self.assertTrue(s["is_10b5_1"])
        self.assertEqual(s["plan_source"], "checkbox")
        self.assertFalse(a["is_10b5_1"])

    def test_checkbox_false_no_footnote(self):
        xml = load("form4_lrcx_checkbox.xml").replace(
            "This transaction was effected pursuant to a Rule 10b5-1 trading plan", "Sold").replace(
            "<aff10b5One>1</aff10b5One>", "<aff10b5One>0</aff10b5One>")
        p = parse.parse_form4(xml)
        self.assertFalse(p["aff10b5one"])
        self.assertFalse(p["rows"][1]["is_10b5_1"])

    def test_open_market_purchase(self):
        p = parse.parse_form4(load("form4_cohr_purchase.xml"))
        self.assertEqual(p["ticker"], "COHR")
        (r,) = p["rows"]
        self.assertEqual(r["code"], "P")
        self.assertEqual(r["direction"], "acquired")
        self.assertEqual(r["shares"], 1000.0)
        self.assertAlmostEqual(r["amount"], 222885.0)
        self.assertFalse(r["is_10b5_1"])
        self.assertEqual(parse.CODE_DESC["P"], "公开市场买入")

    def test_amendment(self):
        p = parse.parse_form4(load("form4a_nvda_parker.xml"))
        self.assertEqual(p["doc_type"], "4/A")
        self.assertEqual(p["rows"][0]["code"], "A")
        self.assertEqual(p["rows"][0]["shares"], 160418.0)

    def test_bad_xml(self):
        with self.assertRaises(ValueError):
            parse.parse_form4("<html>not xml")
        with self.assertRaises(ValueError):
            parse.parse_form4(load("form144_nvda_teter.xml"))


class TestSellToCover(unittest.TestCase):
    def test_cover_footnote(self):
        xml = load("form4_nvda_stevens_nonplan.xml").replace(
            "Held by the Third Millennium Trust",
            "Represents shares of the Issuer's Common Stock required to be sold by the Reporting Person to "
            "cover tax withholding obligations in connection with the vesting of RSUs. Held by the Trust")
        p = parse.parse_form4(xml)
        flags = [r["sell_to_cover"] for r in p["rows"]]
        self.assertIn(True, flags)
        self.assertFalse(parse.parse_form4(load("form4_nvda_stevens_nonplan.xml"))["rows"][0]["sell_to_cover"])


class TestPlanText(unittest.TestCase):
    def test_plan_from_text(self):
        self.assertTrue(parse.plan_from_text("effected pursuant to a Rule 10b5-1 trading plan adopted on May 1, 2026"))
        self.assertTrue(parse.plan_from_text("pursuant to a 10b5-1 plan"))
        self.assertFalse(parse.plan_from_text("This sale was not made pursuant to a Rule 10b5-1 trading plan."))
        self.assertIsNone(parse.plan_from_text("Represents weighted average sales price."))
        self.assertIsNone(parse.plan_from_text(""))


class TestForm144(unittest.TestCase):
    def test_parse(self):
        p = parse.parse_form144(load("form144_nvda_teter.xml"))
        self.assertEqual(p["filer_cik"], "1696841")
        self.assertEqual(p["issuer_cik"], "1045810")
        self.assertEqual(p["insider"], "Teter Timothy S.")
        self.assertEqual(p["relationship"], "Officer")
        self.assertEqual(p["shares"], 30000.0)
        self.assertEqual(p["value"], 4542782.0)
        self.assertEqual(p["approx_sale_date"], "2026-11-19")
        self.assertTrue(p["is_10b5_1"])
        self.assertEqual(p["plan_adoption_dates"], ["2026-05-22"])

    def test_other_issuer_fields(self):
        # a 144 listed under HOOD's submissions but for a different issuer (its fund)
        p = parse.parse_form144(load("form144_hood_other_issuer.xml"))
        self.assertEqual(p["issuer_cik"], "2085091")
        self.assertEqual(p["shares"], 3700000.0)

    def test_not_144(self):
        with self.assertRaises(ValueError):
            parse.parse_form144(load("form4_cohr_purchase.xml"))


class TestNames(unittest.TestCase):
    def test_names_match(self):
        self.assertTrue(parse.names_match("Teter Timothy S.", "Timothy S. Teter"))
        self.assertTrue(parse.names_match("MARK A STEVENS", "STEVENS MARK A"))
        self.assertTrue(parse.names_match("HUANG JEN HSUN", "Jen-Hsun Huang"))
        self.assertFalse(parse.names_match("Colette Kress", "Mark Stevens"))
        self.assertFalse(parse.names_match("John Smith", "Jane Doe Smithers"))


if __name__ == "__main__":
    unittest.main()
