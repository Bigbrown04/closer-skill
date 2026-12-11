import datetime
import importlib.util
import json
import os
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("closer_leads_test", os.path.join(HERE, "leads.py"))
L = importlib.util.module_from_spec(spec)
spec.loader.exec_module(L)
EXAMPLE = os.path.join(HERE, "..", "pipeline", "pipeline.example.json")

FLEET = ('<html><head><title>Green Acres Landscaping | Freehold NJ</title></head><body>'
         '<p>Family owned since 1998. Our crews and trucks serve all of Monmouth County.</p>'
         '<p>Residential and commercial. Now hiring foremen!</p></body></html>')
BARE = "<html><head><title>Freehold Tax &amp; Accounting</title></head><body><p>Call us.</p></body></html>"


def example():
    with open(EXAMPLE, encoding="utf-8") as fh:
        return json.load(fh)


class Audit(unittest.TestCase):
    def test_a_landscaper_with_trucks_and_crews(self):
        sigs, title = L.analyze(FLEET, 1.2, "Landscaper")
        keys = [g["key"] for g in sigs]
        self.assertEqual(set(keys[:3]), {"trade", "trucks", "hiring"})
        for k in ("crews", "service-area", "commercial", "established"):
            self.assertIn(k, keys)
        self.assertEqual(title, "Green Acres Landscaping | Freehold NJ")

    def test_an_accountant_with_a_bare_site_has_no_signals(self):
        sigs, title = L.analyze(BARE, 1.0, "Accountant")
        self.assertEqual(sigs, [])
        self.assertEqual(title, "Freehold Tax & Accounting")

    def test_no_site_still_counts_the_trade(self):
        keys = [g["key"] for g in L.analyze(None, None, "Plumber")[0]]
        self.assertEqual(keys, ["trade", "no-site"])

    def test_script_text_is_ignored(self):
        page = "<html><body><script>var trucks = 1;</script><p>Hello</p></body></html>"
        self.assertEqual(L.analyze(page, 1.0, "")[0], [])

    def test_rank(self):
        rows = [{"name": "A", "website": "a"}, {"name": "B", "website": "b"}]
        audits = [{"gaps": [{"key": "established", "score": 1, "why": "Established business"}]},
                  {"gaps": [{"key": "trucks", "score": 3, "why": "Site mentions trucks, vans or a fleet"}]}]
        ranked = L.rank(rows, audits)
        self.assertEqual([r["name"] for r in ranked], ["B", "A"])
        self.assertEqual(ranked[0]["why"], "Site mentions trucks, vans or a fleet")

    def test_the_example_csv_reads(self):
        rows = L.read_csv(os.path.join(HERE, "leads.example.csv"))
        self.assertEqual(len(rows), 8)
        self.assertEqual(rows[0]["who"], "Mike Russo")


class Outreach(unittest.TestCase):
    def test_add_skips_suppressed_and_existing(self):
        data = example()
        ranked = [{"name": "Mesa Verde Med Spa", "who": "Elena Ruiz", "email": "elena@mesaverdemedspa.com",
                   "website": "x", "why": "No Google Ads tag on the site", "gaps": ["no-ads"]},
                  {"name": "Harbor Lane Dental", "who": "Dana Ortiz", "email": "dana@harborlanedental.com",
                   "website": "x", "why": "No online booking", "gaps": ["no-booking"]},
                  {"name": "Oak Hill Vet", "who": "Sam Park", "email": "sam@oakhillvet.example",
                   "website": "https://oakhillvet.example", "why": "No online booking", "gaps": ["no-booking"]}]
        added, skipped = L.add_leads(data, ranked, 10, 2500, datetime.date(2026, 10, 30))
        self.assertEqual(added, ["sam-oak-hill-vet"])
        self.assertEqual([w for _, w in skipped], ["on the suppression list", "already on the board"])
        self.assertEqual(L.P.validate(data)[0], [])

    def test_draft_has_the_legal_footer_and_the_gap(self):
        d = L.draft(example(), L.load_openers(), "luis-redbud")
        self.assertEqual(d["gap"], "generic")  # the example deal has no fleet signal yet
        self.assertIn("100 Congress Ave", d["body"])
        self.assertIn('Reply "no thanks"', d["body"])
        self.assertEqual(d["subject"], "Work trucks for Redbud Family Chiropractic")

    def test_each_signal_picks_its_own_opener(self):
        data = example()
        d = L.draft(data, L.load_openers(), "luis-redbud", gap="hiring")
        self.assertEqual(d["gap"], "hiring")
        self.assertIn("hiring", d["body"])
        for key, t in L.load_openers().items():
            self.assertLessEqual(len(t["body"].split()), 90, key)

    def test_no_address_no_email(self):
        data = example()
        data["me"]["address"] = None
        with self.assertRaises(L.ProspectError):
            L.draft(data, L.load_openers(), "luis-redbud")

    def test_never_to_do_not_contact_or_twice(self):
        with self.assertRaises(L.ProspectError):
            L.draft(example(), L.load_openers(), "elena-mesa-verde")
        with self.assertRaises(L.ProspectError):
            L.draft(example(), L.load_openers(), "dana-harbor-lane")

    def test_record_needs_a_yes_and_respects_the_cap(self):
        data = example()
        self.assertFalse(L.record(data, "luis-redbud", "Hi Luis", "sure", "2026-10-30T09:00")[0])
        ok, msg = L.record(data, "luis-redbud", "Hi Luis", "yes", "2026-10-30T09:00", "Quick idea")
        self.assertTrue(ok, msg)
        self.assertEqual(L.P.find(data["deals"], "redbud-speed")["stage"], "contacted")
        self.assertEqual(L.P.validate(data)[0], [])
        busy = example()
        for i in range(L.DAILY_CAP):
            L.P.add_activity(busy, date="2026-10-30T08:%02d" % (i % 60), contact_id="luis-redbud", channel="email",
                             type="opening", direction="out", approval="yes")
        self.assertFalse(L.record(busy, "luis-redbud", "Hi", "yes", "2026-10-30T09:00")[0])


if __name__ == "__main__":
    unittest.main()
