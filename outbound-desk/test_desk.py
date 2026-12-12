import contextlib
import importlib.util
import io
import os
import shutil
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("closer_desk_test", os.path.join(HERE, "desk.py"))
D = importlib.util.module_from_spec(spec)
spec.loader.exec_module(D)
EX = os.path.join(HERE, "examples")


class DeskTest(unittest.TestCase):
    CENSUS = []
    API = {}      # url piece -> JSON reply, e.g. {"fx4q-ay7w": [...inspections...]}
    PAGES = {}    # url piece -> website HTML

    def fake_json(self, url, timeout=20):
        for piece, reply in self.API.items():
            if piece in url:
                return reply
        if "az4n-8mr2" in url:
            return self.CENSUS
        return [] if "data.transportation.gov" in url else {"Results": [{}]}

    def fake_text(self, url, timeout=12, limit=0):
        for piece, html in self.PAGES.items():
            if piece in url:
                return html
        raise OSError("no network in tests")

    def setUp(self):
        self._http, self._text = D.http_json, D.http_text
        D.http_json, D.http_text = self.fake_json, self.fake_text
        self.dir = tempfile.mkdtemp()
        self.p = D.paths(self.dir)
        self.run_cmd("setup", "--name", "Zack Example", "--dealership", "Example Chevrolet",
                     "--address", "1 Main St, Freehold, NJ 07728", "--phone", "732-555-0100")

    def tearDown(self):
        D.http_json, D.http_text = self._http, self._text
        shutil.rmtree(self.dir)

    def run_cmd(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = D.main(["--dir", self.dir] + list(args))
        return code, out.getvalue() + err.getvalue()

    def add_all(self):
        for src, f in (("CRM lead", "crm-lead.txt"), ("LinkedIn", "linkedin.txt"), ("Google Maps", "google-maps.txt")):
            self.run_cmd("add", "--id", "mike-green-acres", "--source", src, "--paste-file", os.path.join(EX, f),
                         "--at", "2026-12-11")
        return D.load_profile(self.p, "mike-green-acres")


class Paste(DeskTest):
    def test_labelled_crm_paste(self):
        with open(os.path.join(EX, "crm-lead.txt")) as fh:
            f, _ = D.parse_paste(fh.read())
        self.assertEqual(f["name"], "Mike Russo")
        self.assertEqual(f["email"], "mike@greenacres-landscaping.example")
        self.assertEqual(f["current_vehicles"], "2016 Ford F-350, 148k miles")

    def test_unlabelled_linkedin_paste(self):
        with open(os.path.join(EX, "linkedin.txt")) as fh:
            f, _ = D.parse_paste(fh.read())
        self.assertEqual(f["title"], "Owner")
        self.assertEqual(f["company"], "Green Acres Landscaping")
        self.assertIn("linkedin.com/in/", f["linkedin"])
        self.assertEqual(f["city"], "Freehold, NJ")

    def test_first_and_last_name_and_cell(self):
        f, _ = D.parse_paste("First Name: Ana\nLast Name: Diaz\nCell: 732-555-0177\nana@shoreplumbing.com")
        self.assertEqual(f["name"], "Ana Diaz")
        self.assertEqual(f["mobile"], "732-555-0177")
        self.assertEqual(f["email"], "ana@shoreplumbing.com")

    def test_merge_never_overwrites_and_flags_conflicts(self):
        prof = self.add_all()
        self.assertEqual(prof["phone"], "(732) 555-0142")
        self.assertIn("phone", [c["field"] for c in prof["conflicts"]])
        self.assertEqual(prof["segment"], "landscaping")
        self.assertEqual(len(prof["sources"]), 3)

    def test_segment_detection(self):
        segs = D.read_json(D.SEGMENTS)
        prof = D.new_profile("x")
        prof["company"] = "Shore Line Plumbing & Heating"
        self.assertEqual(D.detect_segment(prof, segs), "plumbing-hvac")
        prof["company"] = "Freehold Tax & Accounting"
        self.assertEqual(D.detect_segment(prof, segs), "professional")


class Sequence(DeskTest):
    def test_plan_is_tailored_and_legal(self):
        self.add_all()
        code, out = self.run_cmd("plan", "--id", "mike-green-acres", "--start", "2026-12-14")
        self.assertEqual(code, 0, out)
        seq = D.read_json(os.path.join(self.p["sequences"], "mike-green-acres.json"))
        chans = [s["channel"] for s in seq["steps"]]
        self.assertNotIn("text", chans)  # no written SMS consent
        self.assertEqual(chans[0], "email")
        first = seq["steps"][0]["body"]
        self.assertIn("Silverado", first)
        self.assertIn("1 Main St, Freehold, NJ 07728", first)  # postal address
        self.assertIn("stop", first)  # opt-out
        self.assertNotIn("LLC", seq["steps"][0]["subject"])
        self.assertIn("I noticed you were looking at the 2027 Silverado", first)
        self.assertIn("Would it be interesting if I sent you some options", first)
        self.assertEqual(seq["steps"][5]["due"], "2027-01-04")  # day 21

    def test_texts_only_with_consent(self):
        prof = D.new_profile("ana-shore")
        prof.update(name="Ana Diaz", company="Shore Plumbing", email="ana@shoreplumbing.com", mobile="732-555-0177",
                    segment="plumbing-hvac")
        prof["consent"]["sms"] = "opted in on credit app 2026-12-01"
        D.write_json(D.profile_path(self.p, "ana-shore"), prof)
        self.run_cmd("plan", "--id", "ana-shore", "--start", "2026-12-14")
        seq = D.read_json(os.path.join(self.p["sequences"], "ana-shore.json"))
        self.assertIn("text", [s["channel"] for s in seq["steps"]])
        self.assertIn("STOP", [s for s in seq["steps"] if s["channel"] == "text"][0]["body"])

    def test_done_needs_a_real_yes_and_dnc_check(self):
        self.add_all()
        self.run_cmd("plan", "--id", "mike-green-acres", "--start", "2026-12-14")
        code, out = self.run_cmd("done", "--id", "mike-green-acres", "--step", "1", "--approval", "yes to all")
        self.assertEqual(code, 1)
        code, out = self.run_cmd("done", "--id", "mike-green-acres", "--step", "1", "--approval", "yes")
        self.assertEqual(code, 0, out)
        code, out = self.run_cmd("done", "--id", "mike-green-acres", "--step", "2", "--result", "voicemail")
        self.assertIn("Do Not Call", out)

    def test_finishing_the_sequence_archives(self):
        self.add_all()
        self.run_cmd("consent", "--id", "mike-green-acres", "--dnc-checked", "2026-12-11")
        self.run_cmd("plan", "--id", "mike-green-acres", "--start", "2026-12-14")
        for n in range(1, 7):
            code, out = self.run_cmd("done", "--id", "mike-green-acres", "--step", str(n), "--approval", "yes",
                                     "--result", "voicemail")
            self.assertEqual(code, 0, out)
        self.assertEqual(D.read_csv(self.p["active"]), [])
        arch = D.read_csv(self.p["archive"])
        self.assertEqual(arch[0]["outcome"], "completed-no-reply")
        self.assertEqual(arch[0]["steps_done"], "6")


class Replies(DeskTest):
    def setUp(self):
        super().setUp()
        self.add_all()
        self.run_cmd("plan", "--id", "mike-green-acres", "--start", "2026-12-14")

    def test_no_archives(self):
        self.run_cmd("reply", "--id", "mike-green-acres", "--text", "Not interested, thanks")
        self.assertEqual(D.read_csv(self.p["archive"])[0]["outcome"], "not-interested")

    def test_stop_goes_on_do_not_contact_forever(self):
        self.run_cmd("reply", "--id", "mike-green-acres", "--text", "Please remove me from your list")
        self.assertEqual(D.read_csv(self.p["archive"])[0]["outcome"], "opted-out")
        code, out = self.run_cmd("plan", "--id", "mike-green-acres")
        self.assertEqual(code, 1)
        self.assertIn("do-not-contact", out)

    def test_interested_reply_is_your_turn(self):
        self.run_cmd("reply", "--id", "mike-green-acres", "--text", "Sure, call me Thursday after 3")
        self.assertEqual(D.read_csv(self.p["active"])[0]["status"], "your-turn")
        self.run_cmd("archive", "--id", "mike-green-acres", "--outcome", "appointment-set", "--note", "Thu 3pm")
        self.assertEqual(D.read_csv(self.p["archive"])[0]["outcome"], "appointment-set")
        self.assertEqual(D.read_csv(self.p["active"]), [])


class Retail(DeskTest):
    def test_focus_lease_paste_gets_the_retail_sequence(self):
        code, out = self.run_cmd("add", "--id", "dana-ortiz", "--source", "FOCUS", "--paste-file",
                                 os.path.join(EX, "focus-retail.txt"))
        self.assertNotIn("company", out.split("still missing")[-1] if "still missing" in out else "")
        prof = D.load_profile(self.p, "dana-ortiz")
        self.assertEqual(prof["segment"], "retail")
        self.assertEqual(prof["maturity"], "03/14/2027")
        self.assertEqual(prof["payments_left"], "3")
        self.assertEqual(prof["mobile"], "(732) 555-0188")
        self.run_cmd("plan", "--id", "dana-ortiz", "--start", "2026-12-14")
        seq = D.read_json(os.path.join(self.p["sequences"], "dana-ortiz.json"))
        first = seq["steps"][0]
        self.assertIn("I noticed your lease is ending in a few months", first["body"])
        self.assertIn("Would it be interesting if I sent you a few options", first["body"])
        self.assertNotIn("linkedin", [s["channel"] for s in seq["steps"]])
        self.assertNotIn("$389", " ".join(s["body"] for s in seq["steps"]))  # never echoes their payment

    def test_when_phrase(self):
        start = D.datetime.date(2026, 12, 14)
        self.assertEqual(D.when_phrase("03/14/2027", start), "in a few months")
        self.assertEqual(D.when_phrase("2027-01-20", start), "next month")
        self.assertEqual(D.when_phrase("2027-10-01", start), "in about 10 months")
        self.assertIsNone(D.when_phrase("2029-01-01", start))
        self.assertIsNone(D.when_phrase("sometime", start))

    def test_mastermind_style_labels(self):
        f, _ = D.parse_paste("Owner: Sam Lee\nEst Equity: $4,200\nLender: Ally\nBPS: 87\nTerm: 72")
        self.assertEqual(f["equity"], "$4,200")
        self.assertEqual(f["lender"], "Ally")
        self.assertEqual(f["score"], "87")


class Sheets(DeskTest):
    def test_payload_mirrors_csvs_and_clears_moved_rows(self):
        self.run_cmd("setup", "--sheet-id", "abc123")
        self.add_all()
        self.run_cmd("plan", "--id", "mike-green-acres", "--start", "2026-12-14")
        code, _ = self.run_cmd("sheets", "--mark-synced")
        self.assertEqual(code, 0)
        pay = D.sheets_payload(self.p)
        self.assertEqual(pay["spreadsheet_id"], "abc123")
        active = pay["tabs"][0]
        self.assertEqual(active["sheet"], "Active")
        self.assertEqual(active["data"][0], D.ACTIVE_COLS)
        self.assertEqual(active["data"][1][0], "mike-green-acres")
        D.sheets_payload(self.p, mark=True)
        self.run_cmd("reply", "--id", "mike-green-acres", "--text", "Not interested")
        pay = D.sheets_payload(self.p)
        self.assertEqual(len(pay["tabs"][0]["data"]), 2)
        self.assertEqual(set(pay["tabs"][0]["data"][1]), {""})  # the old row gets blanked
        self.assertEqual(pay["tabs"][1]["data"][1][-4], "not-interested")


class Import(DeskTest):
    def test_scraper_csv_becomes_profiles(self):
        path = os.path.join(self.dir, "results.csv")
        with open(path, "w") as fh:
            fh.write("title,category,address,website,phone,emails,review_count,review_rating\n"
                     "Shore Line Plumbing & Heating,Plumber,\"9 Bay Ave, Howell, NJ 07731\",shoreline.example,"
                     "(732) 555-0111,office@shoreline.example,40,4.9\n"
                     ",Plumber,,,,,,\n")
        code, out = self.run_cmd("import", "--file", path, "--source", "Google Maps scraper")
        self.assertIn("Imported 1 new", out)
        prof = D.load_profile(self.p, "shore-line-plumbing-heating")
        self.assertEqual(prof["segment"], "plumbing-hvac")
        self.assertEqual(prof["city"], "Howell, NJ")
        self.assertEqual(prof["email"], "office@shoreline.example")
        self.run_cmd("consent", "--id", "shore-line-plumbing-heating", "--email-status", "invalid")
        self.run_cmd("plan", "--id", "shore-line-plumbing-heating", "--start", "2026-12-14")
        seq = D.read_json(os.path.join(self.p["sequences"], "shore-line-plumbing-heating.json"))
        self.assertNotIn("email", [s["channel"] for s in seq["steps"]])


class Table(DeskTest):
    def test_scraper_csv_becomes_a_notion_table(self):
        path = os.path.join(self.dir, "results.csv")
        with open(path, "w") as fh:
            fh.write("input_id,title,category,website,phone,review_count,emails,images\n"
                     "1,Shore Line Plumbing,Plumber,https://shoreline.example,(732) 555-0111,40,"
                     "office@shoreline.example,\"[{\"\"url\"\": \"\"x\"\"}]\"\n"
                     "2,Green Acres,Landscaper,,,12,,[]\n")
        pay = D.table_payload(path, "Plumbers Dec 2026")
        self.assertTrue(pay["schema"].startswith('CREATE TABLE ("title" TITLE'))
        self.assertIn('"website" URL', pay["schema"])
        self.assertIn('"phone" PHONE_NUMBER', pay["schema"])
        self.assertIn('"review_count" NUMBER', pay["schema"])
        self.assertIn('"emails" EMAIL', pay["schema"])
        self.assertNotIn("images", pay["schema"])
        self.assertEqual(pay["rows"][0]["review_count"], 40)
        self.assertNotIn("website", pay["rows"][1])
        self.assertEqual(pay["row_count"], 2)


class Enrich(DeskTest):
    CENSUS = [{"dot_number": "1234567", "legal_name": "GREEN ACRES LANDSCAPING LLC", "phy_city": "FREEHOLD",
               "phy_state": "NJ", "nbr_power_unit": "7", "driver_total": "9", "mcs150_date": "2025-04-02T00:00:00.000"},
              {"dot_number": "999", "legal_name": "GREEN ACRES FARM SUPPLY", "phy_city": "VINELAND", "phy_state": "NJ",
               "nbr_power_unit": "2"}]

    def test_census_match_fills_fleet_size_and_opener(self):
        self.add_all()
        msg = D.enrich_profile(self.p, "mike-green-acres", use_safer=False)
        self.assertIn("USDOT 1234567 (sure match), 7 power units", msg)
        prof = D.load_profile(self.p, "mike-green-acres")
        self.assertEqual(prof["fmcsa"]["drivers"], 9)
        self.assertEqual(prof["fmcsa"]["last_update"], "2025-04-02")
        self.assertEqual(prof["fleet_size"], "7")
        prof["interest"] = None
        D.write_json(D.profile_path(self.p, "mike-green-acres"), prof)
        self.run_cmd("plan", "--id", "mike-green-acres", "--start", "2026-12-14")
        seq = D.read_json(os.path.join(self.p["sequences"], "mike-green-acres.json"))
        # fleet never uses the pasted FOCUS / Mastermind vehicle (2016 Ford F-350) as proof
        self.assertNotIn("F-350", seq["steps"][0]["body"])
        self.assertIn("I noticed Green Acres Landscaping runs 7 trucks under its DOT number", seq["steps"][0]["body"])
        pay = D.notion_payload(self.p)
        self.assertEqual(pay["active"][0]["DOT number"], "1234567")
        self.assertEqual(pay["active"][0]["Power units"], 7)

    def test_no_match_and_network_failure_are_graceful(self):
        self.add_all()
        self.CENSUS = [{"dot_number": "5", "legal_name": "SHORE LINE PLUMBING", "phy_state": "NJ"}]
        self.assertIn("no USDOT registration", D.enrich_profile(self.p, "mike-green-acres", use_safer=False))

        def boom(url, timeout=20):
            raise OSError("down")
        D.http_json = boom
        self.assertIn("lookup failed", D.enrich_profile(self.p, "mike-green-acres", use_safer=False))

    def test_safer_missing_is_skipped(self):
        snap, why = D.safer_check("1234567")
        if snap is None:
            self.assertTrue(why)

    def test_note_from_last30days_goes_to_notion(self):
        self.add_all()
        self.run_cmd("plan", "--id", "mike-green-acres", "--start", "2026-12-14")
        self.run_cmd("note", "--id", "mike-green-acres", "--source", "last30days",
                     "--text", "Posted they're hiring two foremen for spring")
        self.assertEqual(D.notion_payload(self.p)["active"][0]["Recent news"], "Posted they're hiring two foremen for spring")

    def test_import_enriches_automatically(self):
        path = os.path.join(self.dir, "results.csv")
        with open(path, "w") as fh:
            fh.write("title,category,address\nGreen Acres Landscaping,Landscaper,\"18 Orchard Rd, Freehold, NJ 07728\"\n")
        code, out = self.run_cmd("import", "--file", path, "--no-safer")
        self.assertIn("USDOT 1234567", out)


class Vehicles(DeskTest):
    INSPECTIONS = [{"inspection_id": "111", "insp_date": "2026-05-01T00:00:00.000"},
                   {"inspection_id": "222", "insp_date": "2025-09-12T00:00:00.000"}]
    UNITS = [{"inspection_id": "111", "insp_unit_make": "FORD", "insp_unit_vehicle_id_number": "1FTBR1C80LKA12345"},
             {"inspection_id": "111", "insp_unit_make": "WABASH", "insp_unit_vehicle_id_number": "1JJV532W0ML000001"},
             {"inspection_id": "222", "insp_unit_make": "FORD", "insp_unit_vehicle_id_number": "1FTBR1C80LKA12345"}]
    VPIC = {"Results": [{"Make": "FORD", "Model": "Transit", "ModelYear": "2020", "BodyClass": "Van",
                         "VehicleType": "TRUCK"}]}

    def setUp(self):
        super().setUp()
        self.CENSUS = [{"dot_number": "1234567", "legal_name": "GREEN ACRES LANDSCAPING LLC", "phy_city": "FREEHOLD",
                        "phy_state": "NJ", "power_units": "7", "total_drivers": "9"}]

    def strip(self):
        prof = self.add_all()
        prof["interest"] = prof["current_vehicles"] = None
        D.write_json(D.profile_path(self.p, "mike-green-acres"), prof)

    def test_inspection_vin_becomes_vehicle_with_chevy_match(self):
        self.API = {"fx4q-ay7w": self.INSPECTIONS, "wt8s-2hbx": self.UNITS, "vpic": self.VPIC}
        self.strip()
        msg = D.enrich_profile(self.p, "mike-green-acres", use_safer=False)
        self.assertIn("Vehicles with proof: Ford Transit", msg)
        prof = D.load_profile(self.p, "mike-green-acres")
        self.assertEqual(len(prof["vehicles"]), 1)  # same VIN twice, trailer left out
        v = prof["vehicles"][0]
        self.assertEqual((v["vehicle"], v["chevy"], v["kind"]), ("2020 Ford Transit", "Express Cargo", "van"))
        self.assertIn("FMCSA roadside inspection 2026-05-01, VIN 1FTBR1C80LKA12345", v["proof"])
        self.run_cmd("plan", "--id", "mike-green-acres", "--start", "2026-12-14")
        seq = D.read_json(os.path.join(self.p["sequences"], "mike-green-acres.json"))
        body = seq["steps"][0]["body"]
        self.assertIn("I noticed Green Acres Landscaping runs a Ford Transit.", body)
        self.assertIn("options on the Chevy Express Cargo next to the Ford Transit you run now", body)
        self.assertIn("Green Acres Landscaping's vans", seq["steps"][0]["subject"])
        code, out = self.run_cmd("show", "--id", "mike-green-acres")
        self.assertIn("Chevy: Express Cargo", out)
        self.assertIn("proof: FMCSA roadside inspection", out)
        row = D.notion_payload(self.p)["active"][0]
        self.assertEqual(row["Vehicles found"], "Ford Transit")
        self.assertEqual(row["Chevy comparable"], "Ford Transit: Express Cargo")

    def test_website_mention_needs_your_check(self):
        self.PAGES = {"greenacres": "<html><script>var ford='x'</script><p>Our crews roll out in a 2021 Ford F-250 "
                                    "Super Duty with a dump body.</p></html>"}
        self.strip()
        prof = D.load_profile(self.p, "mike-green-acres")
        prof["website"] = "greenacres.example"
        D.write_json(D.profile_path(self.p, "mike-green-acres"), prof)
        D.enrich_profile(self.p, "mike-green-acres", use_safer=False)
        v = D.load_profile(self.p, "mike-green-acres")["vehicles"][0]
        self.assertEqual((v["vehicle"], v["chevy"]), ("2021 Ford F-250", "Silverado 2500HD or 3500HD"))
        self.assertIn("roll out in a 2021 Ford F-250", v["proof"])
        self.run_cmd("plan", "--id", "mike-green-acres", "--start", "2026-12-14")
        seq = D.read_json(os.path.join(self.p["sequences"], "mike-green-acres.json"))
        self.assertIn("[fill: their website mentions the Ford F-250", seq["steps"][0]["body"])

    def test_no_proof_means_no_vehicle_named(self):
        self.CENSUS = []
        self.strip()
        D.enrich_profile(self.p, "mike-green-acres", use_safer=False)
        self.run_cmd("plan", "--id", "mike-green-acres", "--start", "2026-12-14")
        seq = D.read_json(os.path.join(self.p["sequences"], "mike-green-acres.json"))
        self.assertIn("some options that fit the work you do?", seq["steps"][0]["body"])
        for st in seq["steps"]:
            for word in ("Silverado", "Express", "BrightDrop", "Chassis Cab", "Equinox"):
                self.assertNotIn(word, (st.get("subject") or "") + st["body"])
        code, out = self.run_cmd("show", "--id", "mike-green-acres")
        self.assertIn("none yet. Ask what they drive", out)

    def test_scan_text_and_matches(self):
        found = D.scan_text("We ram it home. Fleet: 2019 Ram ProMaster 2500 vans, a Chevy Silverado 2500HD, "
                            "an Isuzu NPR box truck and a Ford dealership down the street.", "test")
        self.assertEqual([(v["vehicle"], v["chevy"].split(" (")[0]) for v in found],
                         [("2019 Ram ProMaster", "Express Cargo"),
                          ("Chevrolet Silverado", "already Chevrolet: newer model year or added units"),
                          ("Isuzu NPR", "Chevrolet Low Cab Forward")])
        self.assertEqual(D.chevy_match("toyota tacoma")["chevy"], "Colorado")
        self.assertEqual(D.chevy_match("ford f-550")["chevy"], "Silverado 4500HD or 5500HD chassis cab")


class FleetSearch(DeskTest):
    def test_queries_cover_towns_in_radius_by_category(self):
        cfg = D.read_json(D.FLEET_SEARCH)
        self.assertEqual(cfg["home"]["radius_miles"], 20)
        lines, towns = D.build_queries(cfg, cfg["home"]["radius_miles"])
        names = {t["name"] for t in towns}
        self.assertIn("Howell", names)
        self.assertNotIn("Toms River", names)  # about 20.6 miles out
        self.assertTrue(all(t["miles"] <= 20 for t in towns))
        self.assertIn("landscaping company in Freehold Township, NJ #!#landscaping|Freehold Township", lines)
        half1, _ = D.build_queries(cfg, 20, part="1/2")
        half2, _ = D.build_queries(cfg, 20, part="2/2")
        self.assertEqual(len(half1) + len(half2), len(lines))
        only, _ = D.build_queries(cfg, 20, categories=["landscaping"])
        self.assertTrue(all("#!#landscaping|" in q for q in only))

    def test_finish_dedupes_filters_and_sorts_by_category(self):
        self.CENSUS = [{"dot_number": "1234567", "legal_name": "GREEN ACRES LANDSCAPING LLC", "phy_city": "HOWELL",
                        "phy_state": "NJ", "nbr_power_unit": "7", "driver_total": "9"}]
        folder = os.path.join(self.dir, "fleet_search", "2026-12-15")
        os.makedirs(folder)
        head = "input_id,title,category,address,phone,emails,latitude,longitude,status,place_id,review_count,review_rating\n"
        rows = ['landscaping|Howell,Green Acres Landscaping,Landscaper,"5 Main St, Howell, NJ 07731",(732) 555-0101,,'
                '40.17,-74.19,Open,p1,40,4.8',
                'landscaping|Jackson,Green Acres Landscaping,Landscaper,"5 Main St, Howell, NJ 07731",(732) 555-0101,,'
                '40.17,-74.19,Open,p1,40,4.8',
                'plumbing-hvac|Brick,Shore Line Plumbing,Plumber,"9 Bay Ave, Brick, NJ 08723",(732) 555-0111,'
                'office@shoreline.example,40.06,-74.13,Open,p2,12,4.5',
                'construction|Trenton,Old Builders,Contractor,"1 St, Philadelphia, PA",,,39.95,-75.16,Open,p3,,',
                'construction|Howell,Closed Paving,Paving,"2 Rd, Howell, NJ 07731",,,40.17,-74.19,Permanently closed,p4,,']
        with open(os.path.join(folder, "results.csv"), "w") as fh:
            fh.write(head + "\n".join(rows) + "\n")
        code, out = self.run_cmd("fleet-search", "finish", "--folder", folder, "--no-safer", "--at", "2026-12-15")
        self.assertEqual(code, 0, out)
        self.assertIn("Kept 2 businesses", out)
        self.assertIn("1 duplicate", out)
        self.assertIn("1 too far", out)
        self.assertIn("1 closed", out)
        listing = D.read_csv(os.path.join(folder, "fleet_search.csv"))
        self.assertEqual([r["Category"] for r in listing], ["2. Landscaping & tree", "3. Plumbing & HVAC"])
        self.assertEqual(listing[0]["Trucks"], "7")
        self.assertEqual(listing[0]["Town"], "Howell")
        self.assertIn("Vehicles found", listing[0])
        self.assertEqual(D.load_profile(self.p, "shore-line-plumbing")["segment"], "plumbing-hvac")
        pay = D.table_payload(os.path.join(folder, "fleet_search.csv"), "Fleet search 2026-12-15")
        self.assertIn('"Category" SELECT(', pay["schema"])
        self.assertIn("'2. Landscaping & tree':", pay["schema"])
        code, out = self.run_cmd("fleet-search", "finish", "--folder", folder, "--no-safer")
        self.assertIn("Kept 2", out)  # not worked yet, so still listed

    def test_run_dry_run_prints_scraper_command(self):
        code, out = self.run_cmd("fleet-search", "run", "--source", "scraper", "--dry-run", "--part", "1/2",
                                 "--scraper", "./google-maps-scraper",
                                 "--at", "2026-12-15")
        self.assertEqual(code, 0, out)
        self.assertIn("-input", out)
        self.assertTrue(os.path.exists(os.path.join(self.dir, "fleet_search", "2026-12-15", "queries.txt")))


class Notion(DeskTest):
    def test_payload_moves_prospect_and_keeps_touches(self):
        self.run_cmd("setup", "--notion", "active=a1", "archive=b2", "dnc=c3", "touches=d4", "page=e5")
        self.add_all()
        self.run_cmd("plan", "--id", "mike-green-acres", "--start", "2026-12-14")
        self.run_cmd("done", "--id", "mike-green-acres", "--step", "1", "--approval", "yes", "--at", "2026-12-14T09:02")
        pay = D.notion_payload(self.p)
        self.assertEqual(pay["notion"]["touches"], "d4")
        self.assertEqual(pay["active"][0]["Desk ID"], "mike-green-acres")
        self.assertEqual(pay["active"][0]["date:Next due:start"], "2026-12-16")
        self.assertEqual(pay["touches"][0]["props"]["Touch key"], "mike-green-acres#1")
        self.assertFalse(pay["touches"][0]["archived"])
        self.run_cmd("reply", "--id", "mike-green-acres", "--text", "Please remove me", "--at", "2026-12-15")
        pay = D.notion_payload(self.p)
        self.assertEqual(pay["active_ids"], [])
        self.assertEqual(pay["archive"][0]["Outcome"], "opted-out")
        self.assertEqual(pay["do_not_contact"][0]["Email"], "mike@greenacres-landscaping.example")
        self.assertTrue(all(t["archived"] for t in pay["touches"]))
        self.assertEqual(pay["touches"][-1]["props"]["Channel"], "reply in")
        code, out = self.run_cmd("setup", "--notion", "bogus=1")
        self.assertEqual(code, 1)


class FleetNoScraper(DeskTest):
    def test_usdot_and_places_feed_one_list_and_respect_the_cap(self):
        self.CENSUS = [{"dot_number": "111", "legal_name": "GREEN ACRES LANDSCAPING LLC", "phy_city": "HOWELL",
                        "phy_state": "NJ", "phy_street": "5 MAIN ST", "phy_zip": "07731", "power_units": "7",
                        "total_drivers": "9", "status_code": "A", "phone": "7325550101"},
                       {"dot_number": "222", "legal_name": "TINY ONE TRUCK CO", "phy_city": "HOWELL", "phy_state": "NJ",
                        "power_units": "1", "status_code": "A"},
                       {"dot_number": "333", "legal_name": "OLD HAULERS INC", "phy_city": "HOWELL", "phy_state": "NJ",
                        "power_units": "5", "status_code": "I"}]
        calls = []

        def post(url, body, headers, timeout=20):
            calls.append(body["textQuery"])
            self.assertEqual(headers["X-Goog-Api-Key"], "dummy-key")
            return {"places": [{"id": "g1", "displayName": {"text": "Shore Line Plumbing"},
                                "formattedAddress": "9 Bay Ave, Howell, NJ 07731", "location": {"latitude": 40.17,
                                                                                               "longitude": -74.19},
                                "nationalPhoneNumber": "(732) 555-0111", "websiteUri": "https://shoreline.example"},
                               {"id": "g2", "displayName": {"text": "Green Acres Landscaping"},
                                "formattedAddress": "5 Main St, Howell, NJ 07731",
                                "location": {"latitude": 40.17, "longitude": -74.19}}]}
        old = D.http_post_json
        D.http_post_json = post
        os.environ["GOOGLE_PLACES_API_KEY"] = "dummy-key"
        try:
            D.write_json(os.path.join(self.dir, "places_usage.json"), {"2026-12": 895})
            code, out = self.run_cmd("fleet-search", "run", "--categories", "plumbing-hvac", "--no-safer",
                                     "--take", "1", "--at", "2026-12-15")
        finally:
            D.http_post_json = old
            del os.environ["GOOGLE_PLACES_API_KEY"]
        self.assertEqual(code, 0, out)
        self.assertIn("USDOT carriers in those towns: 2", out)  # the one-truck carrier fills in (under 2,000)
        self.assertEqual(len(calls), 5)  # stopped at the 900 monthly cap
        self.assertIn("stopped at the monthly cap", out)
        listing = D.read_csv(os.path.join(self.dir, "fleet_search", "2026-12-15", "fleet_search.csv"))
        names = sorted(r["Business"] for r in listing)
        self.assertEqual(names, ["Green Acres Landscaping", "Shore Line Plumbing", "Tiny One Truck"])  # one row each
        self.assertEqual(sorted(r["Batch"] for r in listing), ["Later", "Later", "This week"])  # batch size
        self.assertEqual(listing[0]["Batch"], "This week")
        self.assertIn("This week's batch: 1 to start", out)


class TiersAndRefollow(DeskTest):
    def test_tiers(self):
        prof = D.new_profile("x")
        prof.update(company="X Co", segment="landscaping")
        self.assertEqual(D.fleet_tier(prof)[0], "Van")  # nothing known yet
        prof["fmcsa"] = {"match": "sure", "power_units": 1}
        self.assertEqual(D.fleet_tier(prof)[0], "C")
        prof["fmcsa"]["power_units"] = 3
        self.assertEqual(D.fleet_tier(prof)[0], "B")
        prof["fmcsa"]["power_units"] = 6
        self.assertEqual(D.fleet_tier(prof)[0], "A")
        prof["fmcsa"]["power_units"] = 1
        prof["growth"] = [{"why": "website says \"now hiring drivers\""}]
        tier, why = D.fleet_tier(prof)
        self.assertEqual(tier, "A")
        self.assertIn("now hiring", why)

    def test_growth_from_dot_count_and_website(self):
        self.PAGES = {"greenacres": "<p>Family run. Now hiring crew leaders for spring!</p>"}
        prof = D.new_profile("g")
        prof.update(company="Green Acres Landscaping", segment="landscaping", website="https://greenacres.example",
                    fmcsa={"match": "sure", "power_units": 2})
        D.write_json(D.profile_path(self.p, "g"), prof)
        old = D.census_lookup
        D.census_lookup = lambda c, city=None, state="NJ": {"dot_number": "1", "match": "sure", "power_units": 4,
                                                            "drivers": 4, "last_update": "2026-11-01"}
        try:
            D.enrich_profile(self.p, "g", use_safer=False, when="2026-12-11")
        finally:
            D.census_lookup = old
        prof = D.load_profile(self.p, "g")
        whys = [g["why"] for g in prof["growth"]]
        self.assertEqual(whys[0], "DOT trucks went from 2 to 4")
        self.assertIn("Now hiring", whys[1])
        self.assertEqual(D.fleet_tier(prof)[0], "A")

    def finish(self):
        self.add_all()
        self.run_cmd("consent", "--id", "mike-green-acres", "--dnc-checked", "2026-12-11")
        self.run_cmd("plan", "--id", "mike-green-acres", "--start", "2026-12-14")
        for n in range(1, 7):
            self.run_cmd("done", "--id", "mike-green-acres", "--step", str(n), "--approval", "yes",
                         "--result", "voicemail", "--at", "2027-01-04T10:00")

    def test_no_reply_comes_back_in_three_months_and_repeats(self):
        self.finish()
        arch = D.read_csv(self.p["archive"])
        self.assertEqual(arch[0]["recontact"], "2027-04-04")
        self.assertEqual(arch[0]["round"], "1")
        code, out = self.run_cmd("due", "--today", "2027-04-01")
        self.assertIn("RE-FOLLOW-UP DUE (3 months since their last sequence) (0)", out)
        code, out = self.run_cmd("due", "--today", "2027-04-05")
        self.assertIn("(1)", out.split("RE-FOLLOW-UP")[1].splitlines()[0])
        self.assertIn("--refollow", out)
        code, out = self.run_cmd("plan", "--id", "mike-green-acres", "--refollow", "--start", "2027-04-05")
        self.assertEqual(code, 0, out)
        self.assertIn("Re-follow-up (round 2)", out)
        seq = D.read_json(os.path.join(self.p["sequences"], "mike-green-acres.json"))
        self.assertEqual([s["channel"] for s in seq["steps"]], ["email", "call", "email"])
        self.assertIn("a few months since I reached out", seq["steps"][0]["body"])
        self.assertNotIn("[fill:", seq["steps"][0]["body"].split("Zack")[0])
        for n in range(1, 4):
            self.run_cmd("done", "--id", "mike-green-acres", "--step", str(n), "--approval", "yes",
                         "--result", "voicemail", "--at", "2027-04-15T10:00")
        latest = D.latest_archive(self.p)["mike-green-acres"]
        self.assertEqual((latest["round"], latest["recontact"]), ("2", "2027-07-14"))
        keys = [t["key"] for t in D.touches(self.p)]
        self.assertEqual(len(keys), len(set(keys)))  # round 1 touches kept, none overwritten
        self.assertEqual(len(keys), 9)
        # people on the 3-month track stay out of the weekly fleet search
        self.assertIn("mike-green-acres", D._recently_worked(self.p, days=0))

    def test_weekly_batch_keeps_c_slots(self):
        cfg = {"batch": {"pull_size": 6, "c_share": 1 / 6}}
        rows = [{"Tier": t, "Vehicles found": "", "Trucks": 0, "Phone": "1", "Email": "", "Miles": i}
                for i, t in enumerate(["C", "C", "Van", "B", "A", "A", "B", "Van", "Van"])]
        D.pick_batch(rows, cfg, None)
        week = [r["Tier"] for r in rows if r["Batch"] == "This week"]
        self.assertEqual(sorted(week), ["A", "A", "B", "B", "C", "Van"])  # 5 big (A, B first), 1 C
        rows = [dict(r, Tier="C") for r in rows[:3]]
        D.pick_batch(rows, cfg, None)
        self.assertEqual([r["Batch"] for r in rows], ["This week"] * 3)  # unused big slots go to C

    def test_carrier_list_closest_first_capped_and_filled_with_one_truck(self):
        cfg = D.read_json(D.FLEET_SEARCH)
        towns = D.search_towns(cfg, 20)
        near, far = towns[0]["name"], towns[-1]["name"]
        self.CENSUS = [{"dot_number": "1", "legal_name": "FAR PAVING", "phy_city": D.town_key(far), "power_units": "9",
                        "status_code": "A"},
                       {"dot_number": "2", "legal_name": "NEAR PAVING", "phy_city": D.town_key(near),
                        "power_units": "3", "status_code": "A"},
                       {"dot_number": "3", "legal_name": "ONE TRUCK PAVING", "phy_city": D.town_key(near),
                        "power_units": "1", "status_code": "A"}]
        segs = D.read_json(D.SEGMENTS)
        rows = D.usdot_area_rows(cfg, towns, segs)
        self.assertEqual([r["title"] for r in rows], ["Near Paving", "One Truck Paving", "Far Paving"])
        self.assertTrue(rows[0]["latitude"])  # placed at its town, so distance works
        rows = D.usdot_area_rows(cfg, towns, segs, cap=2)
        self.assertEqual([r["title"] for r in rows], ["Near Paving", "Far Paving"])  # 2+ trucks first, C only fills

    def test_pull_goes_category_first_then_size_then_closest(self):
        cfg = {"batch": {"pull_size": 4, "c_share": 0}}
        rows = [{"Category rank": 2, "Tier": "A", "Miles": 1}, {"Category rank": 1, "Tier": "Van", "Miles": 1},
                {"Category rank": 1, "Tier": "A", "Miles": 9}, {"Category rank": 1, "Tier": "A", "Miles": 2},
                {"Category rank": 3, "Tier": "A", "Miles": 1}]
        for r in rows:
            r["Status"] = "Ready"
        D.assign_pull_order(rows, cfg)
        order = [(r["Category rank"], r["Tier"], r["Miles"]) for r in sorted(rows, key=lambda r: r["Pull order"])]
        self.assertEqual(order, [(1, "A", 2), (1, "A", 9), (1, "Van", 1), (2, "A", 1), (3, "A", 1)])

    def test_a_tier_gets_the_fleet_account_version(self):
        for pid, units in (("big-paving", 8), ("small-paving", 2)):
            prof = D.new_profile(pid)
            prof.update(name="Sam Ortiz", company="%s Co" % pid, segment="construction", email="sam@%s.example" % pid,
                        fmcsa={"match": "sure", "power_units": units})
            D.write_json(D.profile_path(self.p, pid), prof)
            self.run_cmd("plan", "--id", pid, "--start", "2026-12-14")
        big = D.read_json(os.path.join(self.p["sequences"], "big-paving.json"))["steps"][0]["body"]
        small = D.read_json(os.path.join(self.p["sequences"], "small-paving.json"))["steps"][0]["body"]
        self.assertIn("GM Fleet Account Number", big)
        self.assertIn("I noticed big-paving Co runs 8 trucks", big)
        self.assertNotIn("Fleet Account Number", small)
        self.assertIn("smaller fleets", small)
        for body in (big, small):
            self.assertNotRegex(body, r"\$|\bprice|\bpricing|discount|rebate|\u2014")

    def test_stop_ends_the_three_month_track(self):
        self.finish()
        D.add_dnc(self.p, D.load_profile(self.p, "mike-green-acres"), "stop", "2027-02-01")
        code, out = self.run_cmd("due", "--today", "2027-05-01")
        self.assertIn("RE-FOLLOW-UP DUE (3 months since their last sequence) (0)", out)


class MasterList(DeskTest):
    def test_month_fills_master_list_in_batches_of_ten_until_the_cap(self):
        n = []

        def post(url, body, headers, timeout=20):
            n.append(1)
            i = len(n)
            return {"places": [{"id": "g%d" % i, "displayName": {"text": "Biz Number %s Plumbing" % chr(64 + i)},
                                "formattedAddress": "%d Bay Ave, Howell, NJ 07731" % i,
                                "location": {"latitude": 40.17, "longitude": -74.19},
                                "nationalPhoneNumber": "(732) 555-01%02d" % i}]}
        old = D.http_post_json
        D.http_post_json = post
        os.environ["GOOGLE_PLACES_API_KEY"] = "dummy-key"
        try:
            D.write_json(os.path.join(self.dir, "places_usage.json"), {"2026-12": 878})
            code, out = self.run_cmd("fleet-search", "month", "--no-enrich", "--no-safer", "--at", "2026-12-15")
        finally:
            D.http_post_json = old
            del os.environ["GOOGLE_PLACES_API_KEY"]
        self.assertEqual(code, 0, out)
        self.assertEqual(len(n), 22)  # used every search left this month, then stopped
        self.assertIn("Batch 3: 2 checked", out)  # 22 businesses, 10 at a time
        master = D.read_csv(D.master_path(self.p))
        self.assertEqual(len(master), 22)
        self.assertEqual({r["Status"] for r in master}, {"Ready"})
        self.assertEqual(D.read_csv(self.p["active"]), [])  # nothing starts a sequence on its own
        # finishing the same folder again adds nothing twice
        code, out = self.run_cmd("fleet-search", "month", "--no-enrich", "--folder",
                                 os.path.join(self.dir, "fleet_search", "2026-12-15"))
        self.assertEqual(len(D.read_csv(D.master_path(self.p))), 22)
        self.assertIn("22 already on the master list", out)

    def test_pull_keeps_the_tier_mix_and_starts_sequences(self):
        rows = []
        for tier in ("C", "Van", "B", "A"):
            for i in range(10):
                pid = "%s-shop-%d" % (tier.lower(), i)
                prof = D.new_profile(pid)
                prof.update(company="%s Shop %d" % (tier, i), segment="landscaping", phone="732-555-01%02d" % i)
                D.write_json(D.profile_path(self.p, pid), prof)
                rows.append({"Desk ID": pid, "Business": prof["company"], "Tier": tier, "Status": "Ready",
                             "Phone": prof["phone"], "Found": "2026-12-15"})
        D.write_csv(D.master_path(self.p), D.MASTER_COLS, rows)
        code, out = self.run_cmd("pull", "--count", "12", "--start", "2026-12-16")
        self.assertEqual(code, 0, out)
        master = D.read_csv(D.master_path(self.p))
        pulled = [r for r in master if r["Status"] == "In sequence"]
        self.assertEqual(len(pulled), 12)
        self.assertEqual(sorted(r["Tier"] for r in pulled), ["A"] * 10 + ["C"] * 2)  # 1 in 6 for C, A first
        self.assertEqual(len(D.read_csv(self.p["active"])), 12)
        code, out = self.run_cmd("pull", "--count", "12", "--start", "2026-12-23")
        self.assertIn("Heads up: 12 from the 2026-12-16 pull haven't had their first touch yet.", out)
        tiers = sorted(r["Tier"] for r in D.read_csv(D.master_path(self.p)) if r["Pulled"] == "2026-12-23")
        self.assertEqual(tiers, ["B"] * 10 + ["C"] * 2)
        pay = D.notion_payload(self.p)
        self.assertEqual(len(pay["master"]), 40)


if __name__ == "__main__":
    unittest.main()
