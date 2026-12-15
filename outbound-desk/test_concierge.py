import json
import os
import sys
import unittest
import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import concierge as C  # noqa: E402

TODAY = datetime.date(2026, 12, 11)


def cust(**over):
    d = {"header": {"notes": "wants towing"},
         "focus": {"first_name": "PAT", "last_name": "RIVERA", "salesperson": "Zack F",
                   "vehicle": "2024 Chevrolet Silverado 1500 LT", "vin": "1GCUDDED0RZ123456",
                   "estimated_mileage": "28,900", "last_ro": "11/12/2026", "maturity": "05/01/2027",
                   "phone": "(732) 555-0100", "email": "pat@example.com"},
         "mastermind": {"deal_type": "Lease", "equity": "$24,890", "mileage": "27,500"},
         "consent": "Signed text consent"}
    for k, v in over.items():
        d[k].update(v) if isinstance(v, dict) and isinstance(d.get(k), dict) else d.__setitem__(k, v)
    return d


class Build(unittest.TestCase):
    def test_lease_maturing_lane_and_rules(self):
        out = C.cmd_build(cust(), TODAY)
        self.assertEqual((out["status"], out["lane"]), ("OK", "1"))
        t = out["scripts"]["text"]
        self.assertTrue(t.startswith("Hey Pat, it's Zack from Lester Glenn Freehold Chevy. I noticed your Silverado's"))
        self.assertIn("Silverados like yours are in the 95th percentile", t)
        self.assertTrue(t.endswith("Reply STOP to opt out."))
        self.assertEqual(C.check(out["scripts"]), [])
        self.assertEqual(out["channel"], "text")  # touch 1 is always a text
        n = out["notion"]
        self.assertEqual((n["Lane"], n["Status"], n["Touch #"]), ("Lease maturing <6mo", "Not started", 0))
        self.assertEqual(n["Est. equity ($)"], 24890)
        self.assertIn("28,900 mi", n["Current vehicle"])

    def test_other_or_no_salesperson_is_still_worked(self):
        for rep in ("Mike R", ""):
            out = C.cmd_build(cust(focus={"salesperson": rep}), TODAY)
            self.assertEqual((out["status"], out["lane"]), ("OK", "1"))
            self.assertIn("scripts", out)

    def test_mastermind_only_assumes_zack(self):
        d = cust()
        d["focus"] = {}
        d["mastermind"].update({"first_name": "Ann", "vehicle": "2021 Chevrolet Equinox LT", "deal_type": "Finance",
                                "equity": "-1,200"})
        out = C.cmd_build(d, TODAY)
        self.assertEqual(out["lane"], "5")
        self.assertIn("No Focus profile", " ".join(out["flags"]))
        self.assertNotIn("95th", out["scripts"]["text"])

    def test_higher_equity_and_mileage_win(self):
        d = cust(focus={"equity": "1,000", "maturity": "2028-06-01"}, mastermind={"equity": "-500", "mileage": "31,000"})
        out = C.cmd_build(d, TODAY)
        self.assertEqual(out["lane"], "2")  # lease, more than 6 months, higher equity 1,000
        self.assertEqual(out["notion"]["Est. equity ($)"], 1000)
        self.assertIn("31,000 mi", out["notion"]["Current vehicle"])

    def test_lane1_even_with_negative_equity(self):
        out = C.cmd_build(cust(mastermind={"equity": "-4,000"}), TODAY)
        self.assertEqual(out["lane"], "1")
        self.assertNotIn("95th", out["scripts"]["text"])

    def test_cash_service_and_concierge(self):
        self.assertEqual(C.cmd_build(cust(mastermind={"deal_type": "Cash"}), TODAY)["lane"], "6")
        d = cust()
        d["mastermind"] = {}
        d["header"] = {}
        self.assertEqual(C.cmd_build(d, TODAY)["lane"], "7")
        d["focus"]["last_ro"] = "01/02/2023"
        self.assertEqual(C.cmd_build(d, TODAY)["lane"], "8")

    def test_no_written_consent_means_no_text(self):
        rec = C.reconcile(cust(consent="EBR (RO date)"), TODAY)
        _, use, ok = C.draft(rec, "1", 1, TODAY)  # touch 1 is a text
        self.assertEqual(use, "call")
        self.assertIn("shoot you a quick email", C.draft(rec, "1", 1, TODAY)[0]["call"])
        out = C.cmd_build(cust(consent="EBR (RO date)"), TODAY)
        self.assertIn("No written text consent", " ".join(out["next_steps"]))
        out = C.cmd_build(cust(consent="DNC"), TODAY)
        self.assertEqual(out["channel"], "email")

    def test_every_lane_and_touch_follows_the_rules(self):
        cfg = C.config()
        rec = C.reconcile(cust(), TODAY)
        for lane in cfg["lanes"]:
            for touch in range(1, C.touches(lane) + 1):
                scripts, _, _ = C.draft(rec, lane, touch, TODAY)
                self.assertEqual(C.check(scripts), [], (lane, touch))
                self.assertNotIn("[fill:", scripts["text"], (lane, touch))
            self.assertTrue(cfg["lanes"][lane]["touches"][0]["hook"].startswith("I noticed your"), lane)

    def test_not_visible_and_mileage_flags(self):
        out = C.cmd_build(cust(mastermind={"equity": "NOT VISIBLE", "mileage_allowance": "24,000"}), TODAY)
        flags = " ".join(out["flags"])
        self.assertIn("NOT VISIBLE, re-copy: Mastermind equity", flags)
        self.assertIn("Over the lease mileage allowance", flags)

    def test_never_says_even_if_you_dont_buy_from_us(self):
        for line in ("even if you don't buy from us", "even if you do not buy from us", "if you never buy from us",
                     "even if you don\u2019t buy"):
            bad = {"text": "Hey Jo, it's Zack. Want a number, %s? Reply STOP to opt out." % line, "email": "", "call": ""}
            self.assertTrue(C.check(bad), line)
        rec = C.reconcile(cust(mastermind={"deal_type": "Cash"}), TODAY)
        for lane in C.config()["lanes"]:
            for touch in range(1, C.touches(lane) + 1):
                for text in C.draft(rec, lane, touch, TODAY)[0].values():
                    self.assertNotRegex(text, r"(?i)buy from us|don.t buy")

    def test_touch_1_asks_vary_and_lean_into_the_deal(self):
        cfg = C.config()
        asks = {k: l["touches"][0]["ask"] for k, l in cfg["lanes"].items()}
        for lane, ask in asks.items():
            self.assertFalse(ask.startswith("Would it be interesting"), lane)
        for lane in ("2", "4", "6"):
            self.assertIn("Would you consider trading in your {model} if we came to you with a strong trade offer?", asks[lane])
        self.assertGreaterEqual(len(set(asks.values())), 5)

    def test_paid_off_lane_leads_with_expired_warranty_only_when_data_shows_it(self):
        old = cust(focus={"vehicle": "2021 Chevrolet Traverse AWD 4dr Premier", "estimated_mileage": "107,880"},
                   mastermind={"deal_type": "Cash", "mileage": "96,752"})
        out = C.cmd_build(old, TODAY)
        self.assertEqual(out["lane"], "6")
        self.assertIn("I noticed your Traverse's factory warranty is no longer in effect based on its age,",
                      out["scripts"]["text"])
        self.assertEqual(C.check(out["scripts"]), [])
        self.assertIn("and its warranty", out["scripts"]["email"])
        flagged = cust(focus={"vehicle": "2025 Chevrolet Equinox LT", "estimated_mileage": "9,000"},
                       mastermind={"deal_type": "Cash", "mileage": "8,000", "warranty": "Warranty is expired"})
        self.assertIn("warranty is no longer in effect", C.cmd_build(flagged, TODAY)["scripts"]["text"])
        newer = cust(focus={"vehicle": "2024 Chevrolet Equinox LT", "estimated_mileage": "30,000"},
                     mastermind={"deal_type": "Cash", "mileage": "28,000"})
        text = C.cmd_build(newer, TODAY)["scripts"]["text"]
        self.assertIn("Equinox is paid off", text)
        self.assertNotIn("warranty", text)

    def test_banned_words_are_caught(self):
        bad = {"text": "Hey Jo, it's Zack. Your monthly payment could drop $50. Ok?", "email": "", "call": ""}
        self.assertTrue(len(C.check(bad)) >= 3)


class Next(unittest.TestCase):
    ROW = {"Customer": "Pat Rivera", "Lane": "Lease maturing <6mo", "Current vehicle": "2024 Chevrolet Silverado 1500 LT, ~28,900 mi",
           "Est. equity ($)": 24890, "Lease/Loan end": "2027-05-01", "Consent / source": "Signed text consent"}

    def test_touch_done_writes_next_touch(self):
        out = C.cmd_next(self.ROW, 1, "text", TODAY, TODAY)
        n = out["notion"]
        self.assertEqual((n["Touch #"], n["Channel used"], n["Status"]), (1, "Text", "In sequence"))
        self.assertEqual(n["date:Date contacted:start"], "2026-12-11")
        self.assertEqual(out["touch"], 2)
        self.assertIn("lease wraps up in May", n["Text script"])

    def test_last_touch_parks(self):
        out = C.cmd_next(self.ROW, 8, "text", TODAY, TODAY)
        self.assertEqual(out["notion"]["Status"], "No response")

    def test_reply_and_stop(self):
        out = C.cmd_reply(self.ROW, "Replied to text", "Sure, what are my options?", TODAY)
        self.assertEqual(out["notion_sequences"]["Status"], "Moved to Warm Leads")
        self.assertEqual(out["notion_warm_leads"]["Stage"], "New reply")
        out = C.cmd_reply(self.ROW, "Replied to text", "STOP", TODAY)
        self.assertEqual(out["notion_sequences"]["Status"], "Opted out")


if __name__ == "__main__":
    unittest.main()
