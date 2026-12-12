#!/usr/bin/env python3
"""Outbound Desk: paste what you know about a customer, get one profile, a tailored outbound sequence,
a daily to-do list, and an archive of every past prospect. Standard library only. It drafts; it never sends.

  setup     your name, dealership, address, phone (goes in every email footer)
  add       turn pasted text (CRM lead page, LinkedIn, Google Maps, an email...) into a customer profile.
            Run it again with the same --id to merge more pastes into the same profile.
  import    turn a lead list CSV (Google Maps scraper results.csv, /prospector leads.csv) into profiles
  fleet-search run   the monthly fleet search in one go: Google Maps searches for fleet businesses in every
            town within 20 miles, then import, USDOT truck lookup and a list sorted by category
  enrich    look each business up in free USDOT carrier data (trucks, drivers, last update), confirm on
            SAFER when python-safer is installed; runs on its own after every import
  note      add a line to a profile (for example recent news from /last30days)
  consent   record a Do Not Call check, written consent to texts, or an email check result
  show      print one profile
  plan      build the tailored sequence and put the customer on the active list
  due       what to do today, across every active prospect
  next      the next step's draft for one customer
  done      log a step after it went out (emails and texts need your yes, word for word)
  skip      skip a step (wrong number, no LinkedIn...)
  reply     log what they said: a "no" or "stop" ends the sequence and archives them
  archive   end the sequence now and move them to the archive with an outcome
  list      the active list, or --archive for past prospects
  notion    print the lists and every touch as Notion database rows, keyed by Desk ID, for a Notion tool
  table     turn any lead list CSV (Google Maps scraper results.csv, coldoutboundskills list-builder output,
            /prospector leads.csv) into a new Notion database: like a new Google Sheets tab, under Outbound Desk
  sheets    print the three lists as Google Sheets rows, ready for a Google Sheets tool to write
            (the CSV files stay the master copy; the Sheet is a mirror you can open on any device)

    python3 desk.py setup --name "Zack" --dealership "Example Chevrolet" --address "1 Main St, Freehold, NJ 07728" \
        --phone "732-555-0100"
    python3 desk.py add --id mike-green-acres --source "CRM lead" --paste-file /tmp/paste.txt
    python3 desk.py plan --id mike-green-acres --start 2026-12-14
    python3 desk.py due --today 2026-12-16
    python3 desk.py done --id mike-green-acres --step 1 --approval "yes" --at 2026-12-14T09:02
    python3 desk.py reply --id mike-green-acres --text "Not interested, thanks"

Files (all in ./closer/ unless --dir says otherwise):
  profiles/<id>.json       one consolidated profile per customer
  sequences/<id>.json      that customer's steps, drafts and what happened
  outbound_active.csv      everyone with a sequence running (open it in Excel or Google Sheets)
  outbound_archive.csv     every past outbound prospect, with the outcome. Never deleted.
  do_not_contact.csv       anyone who said stop. Checked before every plan and every step.
"""

import argparse
import contextlib
import csv
import datetime
import importlib.util
import io
import json
import os
import re
import sys
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
SEGMENTS = os.path.join(HERE, "segments.json")
SEQUENCE = os.path.join(HERE, "sequence.json")

ACTIVE_COLS = ["id", "name", "company", "segment", "email", "phone", "started", "steps_done", "total_steps",
               "next_step", "next_channel", "next_due", "status"]
ARCHIVE_COLS = ["id", "name", "company", "segment", "email", "phone", "started", "ended", "steps_done",
                "total_steps", "outcome", "recontact", "note", "round"]
DNC_COLS = ["email", "phone", "name", "company", "date", "said"]
OUTCOMES = ("completed-no-reply", "not-interested", "opted-out", "appointment-set", "sold", "bad-data",
            "recontact-later", "handed-off")
NEEDS_YES = ("email", "text", "linkedin")
REFOLLOW_DAYS = 90  # fleet: no reply after a sequence -> a short re-follow-up sequence every 3 months
TIER_ORDER = {"A": 0, "B": 1, "Van": 2, "C": 3}
GROW_RE = re.compile(r"(?i)\b(now hiring|we'?re hiring|we are hiring|hiring (?:drivers|technicians|techs|crew|"
                     r"laborers|foremen|installers|plumbers|electricians)|help wanted|join our (?:team|crew)|"
                     r"new location|second location|now open in|grand opening|expanding (?:to|into|our))\b")

PROFILE_FIELDS = ("name", "title", "company", "industry", "email", "phone", "mobile", "website", "linkedin",
                  "address", "city", "fleet_size", "current_vehicles", "interest", "timeline", "lead_source",
                  # what a dealer CRM (Reynolds FOCUS) or a data-mining tool (Mastermind) shows on an owner
                  "salesperson", "purchase_date", "mileage", "payment", "term", "payments_left", "maturity",
                  "equity", "payoff", "lender", "deal_type", "score")

# Label words seen on dealer CRM lead pages, credit apps, LinkedIn, Google Maps and email signatures.
LABELS = {
    "name": ["name", "full name", "customer", "customer name", "contact", "contact name", "buyer", "owner"],
    "first": ["first name", "first"], "last": ["last name", "last", "surname"],
    "title": ["title", "job title", "position", "role", "headline"],
    "company": ["company", "company name", "business", "business name", "account", "organization", "employer",
                "dealer account"],
    "industry": ["industry", "type", "business type", "category", "trade"],
    "email": ["email", "e-mail", "email address", "primary email"],
    "phone": ["phone", "work phone", "business phone", "office", "office phone", "main", "telephone", "day phone",
              "home phone", "evening phone"],
    "mobile": ["cell", "mobile", "cell phone", "mobile phone"],
    "website": ["website", "web", "url", "site"],
    "linkedin": ["linkedin", "linkedin url"],
    "address": ["address", "street", "street address", "located in"],
    "city": ["city", "town", "location", "area"],
    "fleet_size": ["fleet size", "fleet", "number of vehicles", "# of vehicles", "vehicles in fleet", "trucks",
                   "units"],
    "current_vehicles": ["current vehicle", "current vehicles", "trade", "trade-in", "trade in", "drives",
                         "currently driving", "owned vehicle"],
    "interest": ["vehicle of interest", "interest", "interested in", "looking for", "desired vehicle", "model",
                 "vehicle"],
    "timeline": ["timeline", "timeframe", "purchase timeframe", "buying timeframe", "when"],
    "lead_source": ["lead source", "source", "referral", "referred by", "lead type", "up type", "campaign"],
    # Reynolds FOCUS and Mastermind style labels (guesses until a real paste confirms them)
    "salesperson": ["salesperson", "sales person", "sales rep", "assigned to", "assigned salesperson", "owner rep"],
    "purchase_date": ["purchase date", "sold date", "date sold", "delivery date", "deal date"],
    "mileage": ["mileage", "miles", "odometer", "current mileage", "est mileage", "estimated mileage"],
    "payment": ["payment", "monthly payment", "current payment", "pmt"],
    "term": ["term", "loan term", "lease term"],
    "payments_left": ["payments remaining", "payments left", "remaining payments", "months remaining"],
    "maturity": ["maturity", "maturity date", "lease end", "lease end date", "lease maturity", "contract end"],
    "equity": ["equity", "est equity", "estimated equity", "equity position", "trade equity"],
    "payoff": ["payoff", "est payoff", "estimated payoff", "payoff amount"],
    "lender": ["lender", "bank", "finance source", "lienholder"],
    "deal_type": ["deal type", "sale type", "finance type", "lease/finance", "purchase type"],
    "score": ["score", "bps", "behavior score", "behavior prediction score", "in market score", "buy score",
              "propensity"],
}
LABEL_TO_FIELD = {w: f for f, words in LABELS.items() for w in words}
LABEL_RE = re.compile(r"^\s*([A-Za-z#][A-Za-z#\- /']{0,30}?)\s*[:|\t]\s*(.+?)\s*$")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}")
URL_RE = re.compile(r"(?:https?://)?(?:www\.)?[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.(?:com|net|org|biz|us|co|io)"
                    r"(?:/[^\s]*)?", re.I)
TITLE_AT_RE = re.compile(r"^\s*(Owner|President|CEO|Founder|Co-Founder|Vice President|VP|Manager|General Manager|"
                         r"Operations Manager|Fleet Manager|Office Manager|Partner|Principal|Director)\b[^@\n]*?"
                         r"\s+(?:at|@)\s+(.+?)\s*$", re.I)
TOWN_RE = re.compile(r"\b([A-Z][a-zA-Z.]+(?: [A-Z][a-zA-Z.]+)*),\s*NJ\b")
NO_RE = re.compile(r"\bnot interested\b|\bno,? thanks?\b|\bno thank you\b|\bwe'?re (all )?set\b|"
                   r"\bnot (right )?now\b|\bdon'?t need\b", re.I)
STOP_RE = re.compile(r"\bstop\b|\bunsubscribe\b|\bremove me\b|\btake me off\b|\bdo not (contact|call|email|text)\b|"
                     r"\bdon'?t (contact|call|email|text)\b", re.I)


class DeskError(Exception):
    pass


def _parse_yes():
    path = os.path.join(HERE, "..", "pipeline", "deals.py")
    if os.path.exists(path):
        spec = importlib.util.spec_from_file_location("closer_deals_for_desk", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.parse_yes

    def simple(reply):
        words = re.findall(r"[a-z']+", (reply or "").lower())
        return (bool(words) and words[0] in ("yes", "y")), "only an explicit 'yes' counts"
    return simple


parse_yes = _parse_yes()


# ---------- files ----------

def paths(base):
    return {"base": base, "profiles": os.path.join(base, "profiles"), "sequences": os.path.join(base, "sequences"),
            "active": os.path.join(base, "outbound_active.csv"), "archive": os.path.join(base, "outbound_archive.csv"),
            "dnc": os.path.join(base, "do_not_contact.csv"), "settings": os.path.join(base, "outbound_settings.json")}


def read_json(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)


def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def write_csv(path, cols, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c, "") for c in cols})
    os.replace(tmp, path)


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")


def digits(phone):
    d = re.sub(r"\D", "", phone or "")
    return d[-10:] if len(d) >= 10 else d


def profile_path(p, pid):
    if not re.match(r"^[a-z0-9]+(-[a-z0-9]+)*$", pid or ""):
        raise DeskError("An id is lowercase words joined by dashes, like mike-green-acres (got %r)." % pid)
    return os.path.join(p["profiles"], pid + ".json")


def load_profile(p, pid):
    prof = read_json(profile_path(p, pid))
    if prof is None:
        raise DeskError("No profile %s yet. Paste something in first: desk.py add --id %s --paste-file ..." % (pid, pid))
    return prof


# ---------- paste parsing ----------

def parse_paste(text):
    """Pull profile fields out of pasted text. Returns (fields, leftover_lines).
    Labelled lines ("Phone: 732...") win; then emails, phones and links found anywhere."""
    fields, leftover = {}, []
    first = last = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        m = LABEL_RE.match(line)
        if m and m.group(1).strip().lower() in LABEL_TO_FIELD and not line.lower().startswith(("http", "www")):
            field, value = LABEL_TO_FIELD[m.group(1).strip().lower()], m.group(2).strip()
            if field == "first":
                first = value
            elif field == "last":
                last = value
            elif field == "email":
                em = EMAIL_RE.search(value)
                fields.setdefault("email", em.group(0).lower() if em else value)
            elif field in ("phone", "mobile"):
                fields.setdefault(field, value)
            elif field == "website" and "linkedin.com" in value.lower():
                fields.setdefault("linkedin", value)
            else:
                fields.setdefault(field, value)
            continue
        t = TITLE_AT_RE.match(line)
        if t:
            fields.setdefault("title", line.split(" at ")[0].split(" @ ")[0].strip())
            fields.setdefault("company", t.group(2).strip())
            continue
        used = False
        for em in EMAIL_RE.findall(line):
            fields.setdefault("email", em.lower())
            used = True
        no_email = EMAIL_RE.sub("", line)
        for u in URL_RE.findall(no_email):
            if "linkedin.com" in u.lower():
                fields.setdefault("linkedin", u)
            elif not re.search(r"google\.com|gmail\.com|yahoo\.com", u, re.I):
                fields.setdefault("website", u)
            used = True
        for ph in PHONE_RE.findall(no_email):
            key = "mobile" if re.search(r"\b(cell|mobile|c:)", line, re.I) else "phone"
            fields.setdefault(key, ph.strip())
            used = True
        town = TOWN_RE.search(line)
        if town:
            fields.setdefault("city", town.group(1) + ", NJ")
            if re.match(r"^\d+\s", line):
                fields.setdefault("address", line)
            used = True
        if not used or len(line) > 60:
            leftover.append(line)
    if first or last:
        fields.setdefault("name", " ".join(x for x in (first, last) if x))
    return fields, leftover


RETAIL_FIELDS = ("payment", "maturity", "equity", "payoff", "payments_left", "purchase_date", "score")


def detect_segment(prof, segments):
    if not prof.get("company") and any(prof.get(k) for k in RETAIL_FIELDS) and "retail" in segments:
        return "retail"
    hay = " ".join(str(prof.get(k) or "") for k in ("industry", "company", "title", "website", "interest"))
    hay += " " + " ".join(n["text"] for n in prof.get("notes", []))
    hay = hay.lower()
    best, hits = "other", 0
    for key, seg in segments.items():
        if key.startswith("_"):
            continue
        n = sum(1 for kw in seg["keywords"] if kw in hay)
        if n > hits:
            best, hits = key, n
    return best


def merge(prof, fields, leftover, source, when):
    """Fill empty fields; never overwrite. A different value is kept as a conflict for you to settle."""
    added, conflicts = [], []
    for k, v in fields.items():
        if k not in PROFILE_FIELDS or not v:
            continue
        cur = prof.get(k)
        if not cur:
            prof[k] = v
            added.append(k)
        elif _norm(cur, k) != _norm(v, k):
            c = {"field": k, "kept": cur, "other": v, "source": source}
            if c not in prof["conflicts"]:
                prof["conflicts"].append(c)
                conflicts.append(c)
    for line in leftover:
        prof["notes"].append({"source": source, "date": when, "text": line})
    prof["sources"].append({"source": source, "date": when, "fields": added})
    return added, conflicts


def _norm(v, k):
    if k in ("phone", "mobile"):
        return digits(v)
    return re.sub(r"\s+", " ", str(v)).strip().lower().rstrip("/").replace("https://", "").replace("www.", "")


def new_profile(pid):
    prof = {k: None for k in PROFILE_FIELDS}
    prof.update(id=pid, segment=None, notes=[], conflicts=[], sources=[],
                consent={"dnc_checked": None, "sms": None}, status="profile")
    return prof


# ---------- do-not-contact ----------

def on_dnc(p, prof):
    email = (prof.get("email") or "").lower()
    phones = {digits(prof.get("phone")), digits(prof.get("mobile"))} - {""}
    for r in read_csv(p["dnc"]):
        if email and r.get("email", "").lower() == email:
            return r
        if phones & {digits(r.get("phone"))}:
            return r
    pipeline = read_json(os.path.join(p["base"], "pipeline.json"), {}) or {}
    if email and email in [s.lower() for s in pipeline.get("suppression", [])]:
        return {"said": "on the pipeline suppression list"}
    return None


def add_dnc(p, prof, said, when):
    rows = read_csv(p["dnc"])
    rows.append({"email": prof.get("email") or "", "phone": prof.get("phone") or prof.get("mobile") or "",
                 "name": prof.get("name") or "", "company": prof.get("company") or "", "date": when, "said": said})
    write_csv(p["dnc"], DNC_COLS, rows)


# ---------- the sequence ----------

def weekday(day):
    while day.weekday() >= 5:
        day += datetime.timedelta(days=1)
    return day


def settings(p):
    s = read_json(p["settings"], {}) or {}
    if not s:
        me = (read_json(os.path.join(p["base"], "pipeline.json"), {}) or {}).get("me", {})
        s = {"name": me.get("name"), "dealership": me.get("company"), "address": me.get("address"),
             "phone": me.get("phone"), "offer": me.get("offer")}
    return s


def parse_day(text):
    text = (text or "").strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y", "%b %d, %Y", "%B %d, %Y", "%m/%Y"):
        try:
            return datetime.datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    return None


def when_phrase(maturity, start):
    """'in a few months' style wording for a lease or loan end date, counted from the sequence start."""
    end = parse_day(maturity)
    if end is None or start is None:
        return None
    months = (end.year - start.year) * 12 + end.month - start.month
    if months < 0:
        return None
    if months == 0:
        return "this month"
    if months == 1:
        return "next month"
    if months <= 5:
        return "in a few months"
    if months <= 12:
        return "in about %d months" % months
    return None


def _named(vs):
    """Make + model names we have proof of, non-Chevy first, no repeats."""
    out = []
    for v in sorted(vs, key=lambda v: v["make"] == "Chevrolet"):
        if v.get("model"):
            n = "%s %s" % (v["make"], v["model"])
            if n not in out:
                out.append(n)
    return out


def _a(word):
    return ("an " if word[:1].lower() in "aeiou" else "a ") + word


def proof_line(company, vs):
    """'I noticed ...' from proof only. Website-only proof stays a [fill:] so you confirm it is really theirs."""
    names = _named(vs)
    if not names:
        makes = sorted({v["make"] for v in vs if v.get("make")})
        return ("I noticed %s has %s vehicles on the road." % (company, " and ".join(makes))) if makes else None
    sure = [v for v in vs if v["source"] != "their website"]
    if all(v["make"] == "Chevrolet" for v in vs if v.get("model")):
        line = "I noticed %s already runs %s." % (company, _a("Chevy " + names[0].split(" ", 1)[1]))
    elif len(names) == 1:
        line = "I noticed %s runs %s." % (company, _a(names[0]))
    else:
        line = "I noticed %s's fleet includes %s and %s." % (company, _a(names[0]), _a(names[1]))
    if not sure:
        ex = next(v for v in vs if v.get("model"))
        return "[fill: their website mentions the %s (%s). If it is their own vehicle, use: %s]" % (
            names[0], ex["proof"][:160], line)
    return line


def options_on(vs):
    pairs = []
    for v in vs:
        if v.get("model") and v["make"] != "Chevrolet" and v["kind"] and v["kind"] != "heavy":
            pair = "the Chevy %s next to the %s %s you run now" % (v["chevy"].split(" (")[0], v["make"], v["model"])
            if pair not in pairs:
                pairs.append(pair)
    if pairs:
        return "on " + " and ".join(pairs[:2]) + ", with the upfit already on it"
    if any(v["make"] == "Chevrolet" and v.get("model") for v in vs):
        return "on a newer %s, or on adding one to the fleet" % next(
            "%s %s" % ("Chevy", v["model"]) for v in vs if v["make"] == "Chevrolet" and v.get("model"))
    return "that fit the work you do"


def proof_hook(vs):
    for v in vs:
        if v.get("model") and v["make"] != "Chevrolet" and v["kind"] in ("van", "truck", "suv"):
            return "how the Chevy %s lines up against your %s %s on payload, upfit and service" % (
                v["chevy"].split(" (")[0], v["make"], v["model"])
    return None


def fill_fields(prof, seg, s, offer, start=None):
    first = (prof.get("name") or "").split()[0] if prof.get("name") else None
    vs = all_vehicles(prof)
    kinds = {v["kind"] for v in vs if v.get("kind")}
    word = {frozenset(["van"]): "vans", frozenset(["truck"]): "trucks"}.get(frozenset(kinds), "vehicles")
    city = prof.get("city") or ""
    sig = None
    if s.get("name") and s.get("dealership") and s.get("address"):
        sig = "%s\n%s%s\n%s\n\nIf you'd rather not hear from me, just reply \"stop\" and I won't email again." % (
            s["name"], s["dealership"], ("\n" + s["phone"]) if s.get("phone") else "", s["address"])
    known = [x for x in (prof.get("current_vehicles"), prof.get("fleet_size") and "%s vehicles" % prof["fleet_size"],
                         prof.get("interest")) if x]
    personal = None
    fm = prof.get("fmcsa") or {}
    company = re.sub(r",?\s+(LLC|L\.L\.C\.|Inc\.?|Corp\.?|Co\.|Ltd\.?)$", "", prof.get("company") or "", flags=re.I)
    seen = proof_line(company or "you", vs)
    if prof.get("interest"):
        personal = "I noticed you were looking at the %s." % prof["interest"]
    elif seen:
        personal = seen
    elif fm.get("match") == "sure" and (fm.get("power_units") or 0) >= 2:
        personal = "I noticed %s runs %d trucks under its DOT number." % (
            re.sub(r",?\s+(LLC|Inc\.?|Corp\.?)$", "", prof.get("company") or "", flags=re.I), fm["power_units"])
    elif known:
        personal = "[fill: one true 'I noticed...' line about %s, e.g. from: %s]" % (prof.get("company") or "them",
                                                                           "; ".join(known))
    retail = {k: prof.get(k) for k in ("current_vehicles", "mileage", "maturity", "payments_left", "equity")}
    when = when_phrase(prof.get("maturity"), start)
    kind = "lease" if "lease" in (prof.get("deal_type") or "lease").lower() else "loan"
    if prof.get("maturity") and when:
        reason = "your %s is ending %s" % (kind, when)
    elif prof.get("maturity"):
        reason = "your %s is coming up on %s" % (kind, prof["maturity"])
    elif _num(prof.get("payments_left")) is not None and _num(prof["payments_left"]) <= 6:
        reason = "you're down to your last few payments"
    elif prof.get("payments_left"):
        reason = "you have about %s payments left" % prof["payments_left"]
    elif prof.get("equity"):
        reason = "[fill: an honest line on their trade value; never quote the equity number unless it's confirmed]"
    else:
        reason = None
    return {"retail_reason": reason, "retail_when": prof.get("maturity") or "the end of your loan", "their_vehicle": retail["current_vehicles"] or "your current vehicle",
            "first": first, "company": company or prof.get("name"), "segment_label": seg["label"],
            "area": city.split(",")[0] if city else "Monmouth County", "angle": seg["angle"],
            "hook": seg["hook"], "vehicle_word": word, "options_on": options_on(vs),
            "proof_hook": proof_hook(vs) or seg["hook"],
            "ask_vehicles": ("Is the %s still your main %s?" % (_named(vs)[0], {"vans": "van", "trucks": "truck"}.get(
                word, "vehicle"))) if _named(vs) else "What do they drive now, and what make?",
            "vehicle_word_singular": {"trucks": "truck", "vans": "van"}.get(word, "vehicle"),
            "personal_line": personal, "me": (s.get("name") or "").split()[0] if s.get("name") else None,
            "my_company": s.get("dealership"), "my_phone": s.get("phone"), "signature": sig,
            "offer_line": ("Right now: %s.\n\n" % (offer or s.get("offer"))) if (offer or s.get("offer")) else ""}


def render(text, fields):
    missing = []

    def rep(m):
        v = fields.get(m.group(1))
        if v is None or v == "" and m.group(1) != "offer_line":
            missing.append(m.group(1))
            return "[fill: %s]" % m.group(1)
        return v
    return re.sub(r"\{(\w+)\}", rep, text), missing


def has_need(prof, need):
    if need == "email" and prof["consent"].get("email_status") == "invalid":
        return False
    if need == "sms_consent":
        return bool(prof["consent"].get("sms")) and bool(prof.get("mobile"))
    if need == "phone":
        return bool(prof.get("phone") or prof.get("mobile"))
    return bool(prof.get(need))


def build_plan(prof, segments, template, s, start, offer=None, which=None):
    seg = segments.get(prof.get("segment") or "other", segments["other"])
    fields = fill_fields(prof, seg, s, offer, start)
    steps, n = [], 0
    key = which or seg.get("sequence", "steps")
    if key == "steps" and prof.get("segment") != "retail" and "steps_a" in template and fleet_tier(prof)[0] == "A":
        key = "steps_a"  # A tier: may already have a GM fleet account, so the angle is being their contact on it
    for t in template[key]:
        if not has_need(prof, t["needs"]):
            continue
        n += 1
        body, miss = render(t["body"], fields)
        subj, miss2 = render(t["subject"], fields) if t.get("subject") else (None, [])
        steps.append({"n": n, "day": t["day"], "due": weekday(start + datetime.timedelta(days=t["day"])).isoformat(),
                      "channel": t["channel"], "purpose": t["purpose"], "subject": subj, "body": body,
                      "to": _to(prof, t["channel"]), "missing": sorted(set(miss + miss2)), "status": "pending",
                      "done_at": None, "approval": None, "result": None})
    return steps


def _to(prof, channel):
    return {"email": prof.get("email"), "call": prof.get("phone") or prof.get("mobile"),
            "text": prof.get("mobile"), "linkedin": prof.get("linkedin")}.get(channel)


def next_step(seq):
    for st in seq["steps"]:
        if st["status"] == "pending":
            return st
    return None


def active_row(prof, seq):
    nx = next_step(seq)
    done = sum(1 for st in seq["steps"] if st["status"] == "done")
    return {"id": prof["id"], "name": prof.get("name"), "company": prof.get("company"), "segment": prof.get("segment"),
            "email": prof.get("email"), "phone": prof.get("phone") or prof.get("mobile"), "started": seq["start"],
            "steps_done": done, "total_steps": len(seq["steps"]), "next_step": nx["n"] if nx else "",
            "next_channel": nx["channel"] if nx else "", "next_due": nx["due"] if nx else "",
            "status": seq["status"]}


def save_active(p, prof, seq):
    rows = [r for r in read_csv(p["active"]) if r["id"] != prof["id"]]
    rows.append(active_row(prof, seq))
    rows.sort(key=lambda r: (r.get("next_due") or "9999", r["id"]))
    write_csv(p["active"], ACTIVE_COLS, rows)


def archive(p, pid, outcome, when, note="", recontact=""):
    if outcome not in OUTCOMES:
        raise DeskError("Outcome must be one of: %s" % ", ".join(OUTCOMES))
    prof = load_profile(p, pid)
    seq = read_json(os.path.join(p["sequences"], pid + ".json"))
    if seq is None:
        raise DeskError("%s has no sequence running." % pid)
    for st in seq["steps"]:
        if st["status"] == "pending":
            st["status"] = "cancelled"
    seq.update(status="archived", outcome=outcome, ended=when)
    if outcome == "completed-no-reply" and not recontact and prof.get("segment") != "retail":
        recontact = (datetime.date.fromisoformat(when[:10]) + datetime.timedelta(days=REFOLLOW_DAYS)).isoformat()
    write_json(os.path.join(p["sequences"], pid + ".json"), seq)
    prof["status"] = "archived"
    write_json(profile_path(p, pid), prof)
    write_csv(p["active"], ACTIVE_COLS, [r for r in read_csv(p["active"]) if r["id"] != pid])
    rows = [r for r in read_csv(p["archive"]) if not (r["id"] == pid and r["started"] == seq["start"])]
    rows.append({"id": pid, "name": prof.get("name"), "company": prof.get("company"), "segment": prof.get("segment"),
                 "email": prof.get("email"), "phone": prof.get("phone") or prof.get("mobile"), "started": seq["start"],
                 "ended": when, "steps_done": sum(1 for s in seq["steps"] if s["status"] == "done"),
                 "total_steps": len(seq["steps"]), "outcome": outcome, "recontact": recontact, "note": note,
                 "round": seq.get("round", 1)})
    write_csv(p["archive"], ARCHIVE_COLS, rows)
    return "%s moved to the archive (%s)%s." % (prof.get("name") or pid, outcome,
                                               ("; re-follow-up on %s" % recontact) if recontact else "")


def latest_archive(p):
    """The newest archive row for each prospect."""
    out = {}
    for r in read_csv(p["archive"]):
        if r["id"] not in out or (r.get("ended") or "") >= (out[r["id"]].get("ended") or ""):
            out[r["id"]] = r
    return out


def refollow_due(p, today):
    """Fleet prospects whose 3-month re-follow-up date has come, with no sequence running and no stop."""
    due = []
    for pid, r in latest_archive(p).items():
        if r.get("outcome") != "completed-no-reply" or not r.get("recontact") or r["recontact"] > today:
            continue
        prof = read_json(profile_path(p, pid))
        if not prof or prof.get("status") == "active" or on_dnc(p, prof):
            continue
        due.append(r)
    return sorted(due, key=lambda r: r["recontact"])


def fleet_tier(prof):
    """A = 5+ vehicles or growing, B = 2 to 4, C = 1, Van = count unknown (no DOT number, nothing proven).
    The count is the larger of the trucks under their DOT number and the vehicles we can prove."""
    fm = prof.get("fmcsa") or {}
    units = fm.get("power_units") if fm.get("match") in ("sure", "likely") else None
    proven = len(all_vehicles(prof))
    count = max(units or 0, proven) or None
    grow = prof.get("growth") or []
    if grow:
        return "A", "growing: " + "; ".join(g["why"] for g in grow)
    if count is None:
        return "Van", "vehicle count unknown (no DOT number, nothing proven yet): ask on the first call"
    if count >= 5:
        return "A", "%d vehicles" % count
    if count >= 2:
        return "B", "%d vehicles" % count
    return "C", "1 vehicle"


# ---------- commands ----------

def cmd_setup(p, a):
    s = read_json(p["settings"], {}) or {}
    for k in ("name", "dealership", "address", "phone", "offer", "sheet_id"):
        v = getattr(a, k)
        if v is not None:
            s[k] = v
    for pair in a.notion or []:
        key, _, val = pair.partition("=")
        if key not in NOTION_DBS or not val:
            raise DeskError("--notion takes name=collection-id, name one of: %s" % ", ".join(NOTION_DBS))
        s.setdefault("notion", {})[key] = val
    write_json(p["settings"], s)
    missing = [k for k in ("name", "dealership", "address") if not s.get(k)]
    print("Saved %s." % p["settings"])
    if missing:
        print("Still needed for the email footer (CAN-SPAM): " + ", ".join(missing))


def cmd_add(p, a, segments):
    if a.json:
        fields, leftover = read_json(a.json), []
        leftover = fields.pop("notes", []) if isinstance(fields.get("notes"), list) else []
    else:
        text = sys.stdin.read() if a.paste_file in (None, "-") else open(a.paste_file, encoding="utf-8").read()
        fields, leftover = parse_paste(text)
    pid = a.id or slug(" ".join(x for x in ((fields.get("name") or "").split()[:1] + [fields.get("company") or ""]) if x))
    if not pid:
        raise DeskError("I couldn't find a name or company in that paste. Give it an --id.")
    path = profile_path(p, pid)
    prof = read_json(path) or new_profile(pid)
    when = a.at or datetime.date.today().isoformat()
    added, conflicts = merge(prof, fields, leftover, a.source, when)
    prof["segment"] = a.segment or prof.get("segment_set_by_you") or detect_segment(prof, segments)
    if a.segment:
        prof["segment_set_by_you"] = a.segment
    write_json(path, prof)
    print("Profile %s: %s at %s (%s)" % (pid, prof.get("name") or "?", prof.get("company") or "?", prof["segment"]))
    print("  new from %s: %s" % (a.source, ", ".join(added) or "nothing new"))
    for c in conflicts:
        print("  CHECK %s: kept %r, %s says %r" % (c["field"], c["kept"], c["source"], c["other"]))
    if leftover:
        print("  %d line(s) saved as notes" % len(leftover))
    gaps = [k for k in ("name", "company", "email", "phone") if not prof.get(k)
            and not (k == "company" and prof["segment"] == "retail")
            and not (k == "phone" and prof.get("mobile"))]
    if gaps:
        print("  still missing: " + ", ".join(gaps))
    if on_dnc(p, prof):
        print("  WARNING: this person is on your do-not-contact list.")


IMPORT_COLS = {"company": ("title", "name", "company", "business"), "industry": ("category", "type", "industry"),
               "address": ("address",), "website": ("website",), "phone": ("phone",), "email": ("emails", "email"),
               "name": ("who", "contact", "owner_name"), "city": ("city",)}


def import_rows(p, rows, source, segments, when, segment_for=None):
    """Turn lead-list rows into profiles. Returns (made, merged, skipped, touched ids).
    segment_for(row) can name the segment (the fleet search knows which search found each row)."""
    made = merged = skipped = 0
    touched = []
    for r in rows:
        low = {k.strip().lower(): (v or "").strip() for k, v in r.items() if k}
        fields = {}
        for field, cols in IMPORT_COLS.items():
            for c in cols:
                if low.get(c):
                    fields[field] = low[c]
                    break
        if fields.get("email"):
            em = EMAIL_RE.search(fields["email"])
            fields["email"] = em.group(0).lower() if em else None
        if not fields.get("city") and fields.get("address"):
            town = TOWN_RE.search(fields["address"])
            if town:
                fields["city"] = town.group(1) + ", NJ"
        if not fields.get("company"):
            skipped += 1
            continue
        pid = slug(fields["company"])[:60].strip("-")
        prof = read_json(profile_path(p, pid))
        notes = [low["descriptions"]] if low.get("descriptions") else []
        if low.get("review_count"):
            notes.append("Google rating %s from %s reviews" % (low.get("review_rating") or "?", low["review_count"]))
        if prof is None:
            prof = new_profile(pid)
            made += 1
        else:
            merged += 1
        merge(prof, fields, notes, source, when)
        hint = segment_for(r) if segment_for else None
        prof["segment"] = prof.get("segment_set_by_you") or (hint if hint in segments else None) \
            or detect_segment(prof, segments)
        if on_dnc(p, prof):
            prof["status"] = "do-not-contact"
        write_json(profile_path(p, pid), prof)
        touched.append(pid)
    return made, merged, skipped, touched


def enrich_many(p, ids, use_safer=True, quiet=False):
    for pid in ids:
        if not (load_profile(p, pid).get("fmcsa") or {}).get("checked"):
            msg = enrich_profile(p, pid, use_safer=use_safer)
            if not quiet:
                print("  " + msg)


def cmd_import(p, a, segments):
    with open(a.file, newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    made, merged, skipped, touched = import_rows(p, rows[:a.limit] if a.limit else rows, a.source, segments,
                                                 a.at or datetime.date.today().isoformat())
    print("Imported %d new profiles, merged %d into existing ones, skipped %d rows with no business name." % (
        made, merged, skipped))
    if not a.no_enrich:
        print("Looking each one up in USDOT carrier data (about a second each)...")
        enrich_many(p, touched, use_safer=not a.no_safer)
    print("Next: desk.py show --id <id>, then plan the ones worth a sequence (no bulk plans: one at a time).")


# ---------- the monthly fleet search ----------
FLEET_SEARCH = os.path.join(HERE, "fleet_search.json")


def miles(a_lat, a_lon, b_lat, b_lon):
    import math
    r = 3958.8
    p1, p2 = math.radians(a_lat), math.radians(b_lat)
    dp, dl = p2 - p1, math.radians(b_lon - a_lon)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def search_towns(cfg, radius):
    home = cfg["home"]
    out = []
    for t in cfg["towns"]:
        d = miles(home["lat"], home["lon"], t["lat"], t["lon"])
        if d <= radius:
            out.append(dict(t, miles=round(d, 1)))
    return sorted(out, key=lambda t: t["miles"])


def build_queries(cfg, radius, categories=None, part=None):
    """One Google Maps search per business type per town, tagged '#!#segment|town' so every result
    remembers which category and town found it. part='1/2' and '2/2' split the towns for two runs a month."""
    towns = search_towns(cfg, radius)
    if part:
        k, n = (int(x) for x in part.split("/"))
        towns = towns[k - 1::n]
    lines = []
    for seg, terms in cfg["categories"].items():
        if categories and seg not in categories:
            continue
        for term in terms:
            for t in towns:
                lines.append("%s in %s, NJ #!#%s|%s" % (term, t["name"], seg, t["name"]))
    return lines, towns


def scraper_command(scraper, folder):
    q, out = os.path.join(folder, "queries.txt"), os.path.join(folder, "results.csv")
    return [scraper, "-input", q, "-results", out, "-depth", "1", "-email", "-exit-on-inactivity", "3m"]


def cmd_fleet_start(p, a):
    cfg = read_json(FLEET_SEARCH)
    radius = a.radius or cfg["home"]["radius_miles"]
    lines, towns = build_queries(cfg, radius, a.categories, a.part)
    folder = os.path.join(p["base"], "fleet_search", a.at or datetime.date.today().isoformat())
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "queries.txt"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    print("Fleet search: %d searches (%d business types x %d towns within %s miles of %s)." % (
        len(lines), len(lines) // max(1, len(towns)), len(towns), radius, cfg["home"]["name"]))
    print("Saved %s" % os.path.join(folder, "queries.txt"))
    print("Rough time: %d to %d minutes on a home computer." % (len(lines) * 8 // 60, len(lines) * 20 // 60))
    return folder


RESULT_COLS = ["input_id", "title", "category", "address", "phone", "emails", "website", "latitude", "longitude",
               "status", "place_id", "review_count", "review_rating", "source"]
PLACES_URL = "https://places.googleapis.com/v1/places:searchText"
PLACES_FIELDS = ("places.id,places.displayName,places.formattedAddress,places.location,places.nationalPhoneNumber,"
                 "places.websiteUri,places.primaryTypeDisplayName,places.businessStatus,places.rating,"
                 "places.userRatingCount,nextPageToken")


def http_post_json(url, body, headers, timeout=20):
    h = dict({"Content-Type": "application/json", "User-Agent": "outbound-desk"}, **headers)
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=h, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def town_key(name):
    return re.sub(r"\s+(township|borough|city|village)$", "", (name or "").strip(), flags=re.I).upper()


def usdot_area_rows(cfg, towns, segments, min_units=None, cap=None):
    """Active NJ carriers whose physical city is a town in range, from the free FMCSA Company Census.
    No Google involved. Category comes from the business name (other when it can't tell). Closest towns
    first (each carrier gets its town's center as its spot). Up to usdot.max_carriers (2,000) with
    min_power_units (2) or more trucks; if there are fewer, one-truck carriers fill the rest."""
    ucfg = cfg.get("usdot") or {}
    min_units = min_units if min_units is not None else ucfg.get("min_power_units", 2)
    cap = cap if cap is not None else ucfg.get("max_carriers", 2000)
    by_key = {town_key(t["name"]): t["name"] for t in towns}
    spot = {town_key(t["name"]): t for t in towns}
    keys = sorted(by_key)
    rows, seen = [], set()
    for i in range(0, len(keys), 20):
        chunk = ",".join("'%s'" % k.replace("'", "''") for k in keys[i:i + 20])
        url = CENSUS_URL + "?" + urllib.parse.urlencode(
            {"$where": "phy_state='NJ' AND upper(phy_city) in(%s)" % chunk, "$limit": 5000})
        for r in http_json(url):
            if (r.get("status_code") or "A").upper() != "A" or r.get("dot_number") in seen:
                continue
            units = _num(_get(r, "power_units")) or 0
            if units < 1:
                continue
            seen.add(r.get("dot_number"))
            name = (r.get("dba_name") or r.get("legal_name") or "").strip()
            if not name:
                continue
            title = name.title() if name.isupper() else name
            title = re.sub(r",?\s+(Llc|L\.L\.C\.|Inc\.?|Corp\.?|Co\.?|Ltd\.?)$", "", title, flags=re.I)
            town = by_key.get((r.get("phy_city") or "").strip().upper(), (r.get("phy_city") or "").title())
            seg = detect_segment({"company": title, "industry": "", "notes": []}, segments) or "other"
            t = spot.get((r.get("phy_city") or "").strip().upper()) or {}
            rows.append({"input_id": "%s|%s" % (seg, town), "title": title, "category": "USDOT carrier",
                         "_units": units, "_miles": t.get("miles", 99),
                         "address": ", ".join(x for x in ((r.get("phy_street") or "").title(),
                                                          (r.get("phy_city") or "").title(), "NJ",
                                                          r.get("phy_zip") or "") if x),
                         "phone": r.get("phone") or r.get("cell_phone") or "",
                         "emails": (r.get("email_address") or "").lower(), "website": "",
                         "latitude": t.get("lat", ""), "longitude": t.get("lon", ""), "status": "", "place_id": "usdot:%s" % r.get("dot_number"),
                         "review_count": "", "review_rating": "", "source": "USDOT"})
    rows.sort(key=lambda r: (r["_miles"], -r["_units"]))
    big = [r for r in rows if r["_units"] >= min_units]
    small = [r for r in rows if r["_units"] < min_units]
    picked = big[:cap] + small[:max(0, cap - len(big))]
    picked.sort(key=lambda r: (r["_miles"], -r["_units"]))
    for r in picked:
        del r["_units"], r["_miles"]
    return picked


def places_usage(p, month, add=0):
    path = os.path.join(p["base"], "places_usage.json")
    data = read_json(path, {}) or {}
    data[month] = data.get(month, 0) + add
    if add:
        write_json(path, data)
    return data[month]


def places_rows(p, cfg, towns, categories, key, month, cap=None):
    """Google's official Places API: one search per category per town, stopping at the monthly cap."""
    gp = cfg.get("google_places") or {}
    cap = cap if cap is not None else gp.get("monthly_cap", 900)
    pages = gp.get("pages_per_search", 1)
    rows, stopped = [], False
    order = sorted(cfg["places_queries"].items(), key=lambda kv: cat_rank(cfg, kv[0]))
    for t in towns:  # closest towns first, so if the month runs out it's the far edge that waits
        for seg, query in order:
            if categories and seg not in categories:
                continue
            token = None
            for _ in range(pages):
                if places_usage(p, month) >= cap:
                    stopped = True
                    break
                body = {"textQuery": "%s in %s, NJ" % (query, t["name"]), "pageSize": 20,
                        "locationBias": {"circle": {"center": {"latitude": t["lat"], "longitude": t["lon"]},
                                                    "radius": 8000.0}}}
                if token:
                    body["pageToken"] = token
                res = http_post_json(PLACES_URL, body, {"X-Goog-Api-Key": key, "X-Goog-FieldMask": PLACES_FIELDS})
                places_usage(p, month, 1)
                for pl in res.get("places") or []:
                    loc = pl.get("location") or {}
                    rows.append({"input_id": "%s|%s" % (seg, t["name"]),
                                 "title": (pl.get("displayName") or {}).get("text", ""),
                                 "category": (pl.get("primaryTypeDisplayName") or {}).get("text", ""),
                                 "address": pl.get("formattedAddress", ""), "phone": pl.get("nationalPhoneNumber", ""),
                                 "emails": "", "website": pl.get("websiteUri", ""),
                                 "latitude": loc.get("latitude", ""), "longitude": loc.get("longitude", ""),
                                 "status": "Permanently closed" if pl.get("businessStatus") == "CLOSED_PERMANENTLY"
                                 else "", "place_id": pl.get("id", ""), "review_count": pl.get("userRatingCount", ""),
                                 "review_rating": pl.get("rating", ""), "source": "Google Places API"})
                token = res.get("nextPageToken")
                if not token:
                    break
            if stopped:
                break
        if stopped:
            break
    return rows, stopped


def cmd_fleet_run(p, a, segments):
    cfg = read_json(FLEET_SEARCH)
    sources = [x.strip() for x in (a.source or "usdot,places").split(",") if x.strip()]
    if "scraper" in sources:
        return cmd_fleet_run_scraper(p, a, segments)
    radius = a.radius or cfg["home"]["radius_miles"]
    towns = search_towns(cfg, radius)
    if a.part:
        k, n = (int(x) for x in a.part.split("/"))
        towns = towns[k - 1::n]
    when = a.at or datetime.date.today().isoformat()
    folder = os.path.join(p["base"], "fleet_search", when)
    os.makedirs(folder, exist_ok=True)
    rows = []
    cats = len([c for c in cfg["places_queries"] if not a.categories or c in a.categories])
    print("Fleet search: %d towns within %s miles of %s%s." % (len(towns), radius, cfg["home"]["name"],
                                                             (", part " + a.part) if a.part else ""))
    if a.dry_run:
        print("Would check USDOT carriers in those towns, then make up to %d Google Places searches "
              "(%d categories x %d towns; %d used so far this month)." % (
                  cats * len(towns), cats, len(towns), places_usage(p, when[:7])))
        return
    if "usdot" in sources:
        try:
            got = usdot_area_rows(cfg, towns, segments)
            print("USDOT carriers in those towns: %d" % len(got))
            rows += got
        except Exception as e:
            print("USDOT list failed (%s); carrying on." % e.__class__.__name__)
    if "places" in sources:
        key = os.environ.get("GOOGLE_PLACES_API_KEY") or (read_json(p["settings"], {}) or {}).get("places_key")
        if not key:
            print("Google Places skipped: set GOOGLE_PLACES_API_KEY (free tier, see CONFIGURATION in SKILL.md).")
        else:
            got, stopped = places_rows(p, cfg, towns, a.categories, key, when[:7])
            print("Google Places results: %d (%d searches used this month%s)" % (
                len(got), places_usage(p, when[:7]), ", stopped at the monthly cap" if stopped else ""))
            rows += got
    write_csv(os.path.join(folder, "results.csv"), RESULT_COLS, rows)
    a.folder = folder
    cmd_fleet_finish(p, a, segments)


def cmd_fleet_run_scraper(p, a, segments):
    folder = cmd_fleet_start(p, a)
    cmd = scraper_command(a.scraper or "google-maps-scraper", folder)
    if a.dry_run:
        print("Would run: " + " ".join(cmd))
        return
    import subprocess
    print("Running the Google Maps scraper. Leave this window open; it stops on its own.")
    try:
        subprocess.run(cmd, check=True)
    except (OSError, subprocess.CalledProcessError) as e:
        raise DeskError("The scraper didn't finish (%s). Its results so far are in %s; run "
                        "desk.py fleet-search finish --folder %s when you're ready." % (e, folder, folder))
    a.folder = folder
    cmd_fleet_finish(p, a, segments)


def _recently_worked(p, days=180):
    cutoff = (datetime.date.today() - datetime.timedelta(days=days)).isoformat()
    ids = {r["id"] for r in read_csv(p["active"])}
    ids |= {r["id"] for r in read_csv(p["archive"]) if (r.get("ended") or "") >= cutoff}
    ids |= {pid for pid, r in latest_archive(p).items() if r.get("recontact")}  # on the 3-month track already
    return ids


LIST_COLS = ("Business", "Category rank", "Category", "Tier", "Tier why", "Source", "Town", "Miles", "Phone", "Email", "Website", "DOT number",
             "Trucks", "Drivers", "Vehicles found", "Chevy comparable", "Vehicle proof", "Google rating", "Reviews",
             "Desk ID")
MASTER_COLS = ("Desk ID", "Business", "Pull order", "Category rank", "Category", "Tier", "Tier why", "Status",
               "Found", "Pulled") + LIST_COLS[5:-1]


def seg_labels(segments):
    return {k: v.get("short", v["label"]) for k, v in segments.items() if not k.startswith("_")}


def _f(v, default):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def cat_rank(cfg, seg):
    """1 = best fleet category ... 6, from fleet_search.json category_rank; anything else after."""
    return (cfg.get("category_rank") or {}).get(seg, 7)


def batch_rank(x):
    """Pull order: category rank first, then size tier, then closest to the dealership, then proof,
    trucks and a way to reach them."""
    return (_f(x.get("Category rank"), 7), TIER_ORDER.get(x["Tier"], 9), _f(x.get("Miles"), 99),
            0 if x.get("Vehicles found") else 1, -_f(x.get("Trucks"), 0), 0 if x.get("Phone") else 1,
            0 if x.get("Email") else 1)


def pick_batch(out, cfg, take=None):
    """Mark each row's Batch: This week or Later. take rows (default batch.pull_size) are picked: c_share
    of them (1 in 6) are one-truck (C) businesses, the rest A, then B, then Van, best first. Slots one
    group can't fill go to the other. A pull of 100 is about 83 A/B/Van and 17 C."""
    batch = cfg.get("batch") or {}
    take = take if take is not None else batch.get("pull_size", 100)
    c_slots = round(take * batch.get("c_share", 25 / 150))
    ranked = sorted(out, key=batch_rank)
    big = [r for r in ranked if r["Tier"] != "C"]
    small = [r for r in ranked if r["Tier"] == "C"]
    n_small = min(len(small), c_slots)
    n_big = min(len(big), take - n_small)
    n_small = min(len(small), take - n_big)
    chosen = {id(r) for r in big[:n_big] + small[:n_small]}
    for row in out:
        row["Batch"] = "This week" if id(row) in chosen else "Later"
    return take, c_slots


def filter_results(p, cfg, rows, radius, skip_ids=()):
    """One row per business: drops repeats, closed, too far, worked recently, on the 3-month track,
    already in skip_ids (e.g. the master list), and anyone on Do Not Contact. Returns (keep, why_out)."""
    home = cfg["home"]
    seen, keep, why_out = set(), [], {"duplicate": 0, "too far": 0, "closed": 0, "worked recently": 0,
                                     "already on the master list": 0, "do not contact": 0}
    busy = _recently_worked(p)
    for r in rows:
        key = r.get("place_id") or r.get("cid") or slug((r.get("title") or "") + (r.get("phone") or ""))
        if not r.get("title") or key in seen:
            why_out["duplicate"] += 1
            continue
        seen.add(key)
        if "closed" in (r.get("status") or "").lower():
            why_out["closed"] += 1
            continue
        try:
            if miles(home["lat"], home["lon"], float(r["latitude"]), float(r["longitude"])) > radius + 2:
                why_out["too far"] += 1
                continue
        except (KeyError, TypeError, ValueError):
            pass
        pid = slug(r["title"])[:60].strip("-")
        same = "name:" + " ".join(sorted(name_tokens(r["title"])))
        if same in seen:
            why_out["duplicate"] += 1
            continue
        seen.add(same)
        if pid in busy:
            why_out["worked recently"] += 1
            continue
        if pid in skip_ids:
            why_out["already on the master list"] += 1
            continue
        if on_dnc(p, {"email": (EMAIL_RE.search(r.get("emails") or "") or [None])[0] if r.get("emails") else None,
                      "phone": r.get("phone")}):
            why_out["do not contact"] += 1
            continue
        keep.append(r)
    return keep, why_out


def listing_row(p, r, pid, cfg, labels):
    """One business as a list row: tier, contact info, trucks and the vehicles we can prove."""
    home = cfg["home"]
    prof = load_profile(p, pid)
    fm = prof.get("fmcsa") or {}
    found, chevy, proof = vehicle_summary(all_vehicles(prof))
    try:
        dist = round(miles(home["lat"], home["lon"], float(r["latitude"]), float(r["longitude"])), 1)
    except (KeyError, TypeError, ValueError):
        dist = ""
    tier, tier_why = fleet_tier(prof)
    rank = cat_rank(cfg, prof["segment"])
    return {"Business": prof.get("company"), "Tier": tier, "Tier why": tier_why,
            "Category rank": rank, "Category": "%d. %s" % (rank, labels.get(prof["segment"], prof["segment"])),
            "Source": "FMCSA list" if r.get("source") == "USDOT" else "Google Places",
            "Town": (r.get("input_id") or "|").split("|")[-1] or prof.get("city") or "", "Miles": dist,
            "Phone": prof.get("phone") or "", "Email": prof.get("email") or "",
            "Website": prof.get("website") or "", "DOT number": fm.get("dot_number") or "",
            "Trucks": fm.get("power_units") if fm.get("power_units") is not None else "",
            "Drivers": fm.get("drivers") if fm.get("drivers") is not None else "",
            "Vehicles found": found, "Chevy comparable": chevy, "Vehicle proof": proof,
            "Google rating": r.get("review_rating") or "", "Reviews": r.get("review_count") or "",
            "Desk ID": pid}


def read_results(folder):
    results = os.path.join(folder, "results.csv")
    if not os.path.exists(results):
        raise DeskError("No results.csv in %s yet." % folder)
    with open(results, newline="", encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


def assign_pull_order(master, cfg):
    """Number every Ready row 1, 2, 3... in the order pulls will take them (pull after pull of
    batch.pull_size, each with the same category-first mix), so the master list reads top to bottom."""
    ready = [r for r in master if r.get("Status") == "Ready"]
    for r in master:
        r["Pull order"] = ""
    n = 0
    while ready:
        pick_batch(ready, cfg)
        now = sorted([r for r in ready if r["Batch"] == "This week"], key=batch_rank)
        if not now:
            break
        for r in now:
            n += 1
            r["Pull order"] = n
        ready = [r for r in ready if r["Batch"] != "This week"]
    for r in master:
        r.pop("Batch", None)


def master_path(p):
    return os.path.join(p["base"], "fleet_master.csv")


def cmd_fleet_month(p, a, segments):
    """The once-a-month search: every town, every category, until the free Google searches for the
    month are used up. Then each business is checked 10 at a time and added to the master list, which
    is saved after every batch, so a stop halfway loses nothing (run it again with --folder to finish)."""
    cfg = read_json(FLEET_SEARCH)
    radius = a.radius or cfg["home"]["radius_miles"]
    when = a.at or datetime.date.today().isoformat()
    size = a.batch_size or (cfg.get("batch") or {}).get("check_size", 10)
    if a.folder:
        folder = a.folder
    else:
        towns = search_towns(cfg, radius)
        folder = os.path.join(p["base"], "fleet_search", when)
        cats = len([c for c in cfg["places_queries"] if not a.categories or c in a.categories])
        gp = cfg.get("google_places") or {}
        left = max(0, gp.get("monthly_cap", 900) - places_usage(p, when[:7]))
        print("Monthly fleet search: %d towns within %s miles, %d categories. Google searches left this month: "
              "%d of %d." % (len(towns), radius, cats, left, gp.get("monthly_cap", 900)))
        if a.dry_run:
            print("Would check USDOT carriers in every town, then search Google until the %d left are used, then "
                  "check the businesses %d at a time into the master list." % (left, size))
            return
        os.makedirs(folder, exist_ok=True)
        rows = []
        try:
            got = usdot_area_rows(cfg, towns, segments)
            print("USDOT carriers: %d" % len(got))
            rows += got
        except Exception as e:
            print("USDOT list failed (%s); carrying on with Google." % e.__class__.__name__)
        key = os.environ.get("GOOGLE_PLACES_API_KEY") or (read_json(p["settings"], {}) or {}).get("places_key")
        if not key:
            print("Google Places skipped: set GOOGLE_PLACES_API_KEY (free tier, see SKILL.md step 14).")
        else:
            got, stopped = places_rows(p, cfg, towns, a.categories, key, when[:7])
            print("Google Places results: %d (%d searches used this month%s)" % (
                len(got), places_usage(p, when[:7]), ", all of the free allowance" if stopped else ""))
            rows += got
        write_csv(os.path.join(folder, "results.csv"), RESULT_COLS, rows)
    rows = read_results(folder)
    master = read_csv(master_path(p))
    have = {r["Desk ID"] for r in master}
    keep, why_out = filter_results(p, cfg, rows, radius, skip_ids=have)
    home = cfg["home"]
    # closest to the dealership first, so the master list fills from the inside out
    def dist(r):
        lat, lon = _f(r.get("latitude"), None), _f(r.get("longitude"), None)
        return 99 if lat is None or lon is None else miles(home["lat"], home["lon"], lat, lon)
    keep.sort(key=dist)
    print("%d businesses to check, closest first. Left out: %s." % (
        len(keep), ", ".join("%d %s" % (n, k) for k, n in why_out.items() if n) or "none"))
    labels = seg_labels(segments)

    def seg_of(r):
        return (r.get("input_id") or "").split("|")[0] or None
    added = 0
    for b in range(0, len(keep), size):
        chunk = keep[b:b + size]
        _, _, _, ids = import_rows(p, chunk, "Fleet search %s" % when, segments, when, seg_of)
        if not a.no_enrich:
            enrich_many(p, ids, use_safer=not a.no_safer, quiet=True)
        tiers = {}
        for r, pid in zip([r for r in chunk if r.get("title")], ids):
            if pid in have:
                continue
            row = listing_row(p, r, pid, cfg, labels)
            row.update(Status="Ready", Found=when, Pulled="")
            master.append(row)
            have.add(pid)
            added += 1
            tiers[row["Tier"]] = tiers.get(row["Tier"], 0) + 1
        assign_pull_order(master, cfg)
        write_csv(master_path(p), MASTER_COLS, master)
        print("  Batch %d: %d checked (%s)" % (b // size + 1, len(chunk),
                                               ", ".join("%s %d" % (t, tiers[t]) for t in sorted(
                                                   tiers, key=lambda t: TIER_ORDER.get(t, 9))) or "none new"))
    ready = [r for r in master if r["Status"] == "Ready"]
    counts = {}
    for r in ready:
        counts[r["Tier"]] = counts.get(r["Tier"], 0) + 1
    print("Master list: %d added this run, %d ready to pull (%s), %d in all. Saved %s" % (
        added, len(ready), ", ".join("%s %d" % (t, counts[t]) for t in sorted(counts, key=lambda t: TIER_ORDER.get(t, 9))),
        len(master), master_path(p)))
    print("Next: desk.py notion (sync the Master List), then desk.py pull --count 100 when you're ready.")


def cmd_pull(p, a, segments):
    """Move leads from the master list into sequences, keeping the tier mix (pick_batch)."""
    cfg = read_json(FLEET_SEARCH)
    master = read_csv(master_path(p))
    if not master:
        raise DeskError("The master list is empty. Run desk.py fleet-search month first.")
    last = sorted({r["Pulled"] for r in master if r.get("Pulled")})
    if last:
        prev = {r["Desk ID"] for r in master if r.get("Pulled") == last[-1] and r["Status"] == "In sequence"}
        waiting = [r for r in read_csv(p["active"]) if r["id"] in prev and r["steps_done"] in ("", "0")]
        if waiting:
            print("Heads up: %d from the %s pull haven't had their first touch yet." % (len(waiting), last[-1]))
    ready = [r for r in master if r["Status"] == "Ready"]
    pick_batch(ready, cfg, a.count)
    chosen = sorted([r for r in ready if r["Batch"] == "This week"], key=lambda r: (_f(r.get("Pull order"), 1e9),
                                                                                  batch_rank(r)))
    when = a.start or datetime.date.today().isoformat()
    started, skipped, tiers = 0, [], {}
    for r in chosen:
        pa = argparse.Namespace(id=r["Desk ID"], start=when, offer=None, replace=False, refollow=False)
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                cmd_plan(p, pa, segments)
            r["Status"], r["Pulled"] = "In sequence", when
            started += 1
            tiers[r["Tier"]] = tiers.get(r["Tier"], 0) + 1
        except DeskError as e:
            r["Status"], r["Pulled"] = ("Do not contact" if "do-not-contact" in str(e) else "No contact info"), when
            skipped.append("%s (%s)" % (r["Business"], r["Status"]))
    assign_pull_order(master, cfg)
    write_csv(master_path(p), MASTER_COLS, master)
    print("Pulled %d into sequences starting %s: %s." % (started, when, ", ".join(
        "%s %d" % (t, tiers[t]) for t in sorted(tiers, key=lambda t: TIER_ORDER.get(t, 9))) or "none"))
    if skipped:
        print("Left out (marked on the master list): " + "; ".join(skipped))
    print("%d still ready on the master list." % sum(1 for r in master if r["Status"] == "Ready"))
    print("Next: desk.py notion to sync, then desk.py due each morning.")


def cmd_fleet_finish(p, a, segments):
    cfg = read_json(FLEET_SEARCH)
    folder = a.folder
    rows = read_results(folder)
    radius = a.radius or cfg["home"]["radius_miles"]
    keep, why_out = filter_results(p, cfg, rows, radius)

    def seg_of(r):
        return (r.get("input_id") or "").split("|")[0] or None
    when = a.at or datetime.date.today().isoformat()
    made, merged, skipped, touched = import_rows(p, keep, "Fleet search %s" % when, segments, when, seg_of)
    print("Kept %d businesses (%d new, %d already known). Left out: %s." % (
        len(touched), made, merged, ", ".join("%d %s" % (n, k) for k, n in why_out.items() if n) or "none"))
    if not a.no_enrich:
        print("Looking each one up in USDOT carrier data, inspection records and their website for vehicles...")
        enrich_many(p, touched, use_safer=not a.no_safer, quiet=True)
    labels = seg_labels(segments)
    cols = list(LIST_COLS)
    out = [listing_row(p, r, pid, cfg, labels) for r, pid in zip([r for r in keep if r.get("title")], touched)]
    # The weekly batch: see pick_batch. The rest wait as "Later" instead of being lost.
    take, c_slots = pick_batch(out, cfg, getattr(a, "take", None))
    rank = batch_rank
    cols.insert(0, "Batch")
    out.sort(key=lambda x: (x["Batch"] != "This week", x["Category"], rank(x)))
    combined = os.path.join(folder, "fleet_search.csv")
    write_csv(combined, cols, out)
    counts = {}
    for row in out:
        counts[row["Category"]] = counts.get(row["Category"], 0) + 1
    print("By category:")
    for cat, n in sorted(counts.items(), key=lambda kv: -kv[1]):
        trucks = sum(1 for row in out if row["Category"] == cat and row["Trucks"] not in ("", 0))
        seen = sum(1 for row in out if row["Category"] == cat and row["Vehicles found"])
        print("  %-45s %4d businesses, %d with DOT-registered trucks, %d with vehicles we can prove" % (
            cat, n, trucks, seen))
    print("Saved %s" % combined)
    now = [row for row in out if row["Batch"] == "This week"]
    print("This week's batch: %d to start (up to %d A/B/Van, A first, and %d C); %d marked Later."
          % (len(now), take - c_slots, c_slots, len(out) - len(now)))
    tiers = {}
    for row in now:
        tiers[row["Tier"]] = tiers.get(row["Tier"], 0) + 1
    print("  " + ", ".join("%s: %d" % (t, tiers[t]) for t in sorted(tiers, key=lambda t: TIER_ORDER.get(t, 9))))
    for row in now:
        print("  %-4s %-40s %-28s %s" % (row["Tier"], row["Business"], row["Category"], row["Desk ID"]))
    print('Next: desk.py table --file %s --name "Fleet search %s" (a Notion table with a board by category).'
          % (combined, when))


# ---------- enrichment: USDOT carrier data ----------
# The FMCSA Company Census File on data.transportation.gov (the dataset afeld/sodapy reads), queried with
# Socrata's plain HTTP API so nothing has to be installed. Column names differ between FMCSA exports, so
# each value is read from the first column that exists.
CENSUS_URL = "https://data.transportation.gov/resource/az4n-8mr2.json"
CENSUS_COLS = {"dot": ("dot_number", "usdot_number", "usdot"), "name": ("legal_name",), "dba": ("dba_name",),
               "city": ("phy_city", "physical_city", "city"), "state": ("phy_state", "physical_state", "state"),
               "power_units": ("nbr_power_unit", "power_units", "tot_pwr", "power_unit_count"),
               "drivers": ("driver_total", "total_drivers", "drivers"),
               "updated": ("mcs150_date", "mcs_150_date", "mcs150_form_date")}
NAME_NOISE = re.compile(r"\b(llc|l l c|inc|incorporated|corp|corporation|co|company|ltd|the|and|of)\b")


def http_json(url, timeout=20):
    headers = {"Accept": "application/json", "User-Agent": "outbound-desk"}
    if os.environ.get("SOCRATA_APP_TOKEN"):
        headers["X-App-Token"] = os.environ["SOCRATA_APP_TOKEN"]
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def name_tokens(name):
    text = re.sub(r"[^a-z0-9 ]+", " ", (name or "").lower().replace("&", " and "))
    return set(NAME_NOISE.sub(" ", text).split())


def _get(row, key):
    for c in CENSUS_COLS[key]:
        if row.get(c) not in (None, ""):
            return row[c]
    return None


def census_lookup(company, city=None, state="NJ"):
    """Best USDOT match for a business, or None. A match needs the same name words; the same town makes it sure."""
    words = sorted(name_tokens(company), key=len, reverse=True)
    if not words:
        return None
    key = words[0].upper().replace("'", "''")
    where = "upper(legal_name) like '%%%s%%' AND phy_state='%s'" % (key, state)
    url = CENSUS_URL + "?" + urllib.parse.urlencode({"$where": where, "$limit": 50})
    best, best_score = None, 0.0
    want, town = name_tokens(company), (city or "").split(",")[0].strip().lower()
    for row in http_json(url):
        for nm in (_get(row, "name"), _get(row, "dba")):
            got = name_tokens(nm)
            if not got:
                continue
            score = len(want & got) / len(want | got)
            same_town = bool(town) and (_get(row, "city") or "").strip().lower() == town
            score += 0.25 if same_town else 0
            if score > best_score:
                best, best_score = (row, nm, same_town, len(want & got) / len(want | got)), score
    if best is None or best[3] < 0.6:
        return None
    row, nm, same_town, overlap = best
    return {"dot_number": _get(row, "dot"), "name": nm, "city": _get(row, "city"),
            "power_units": _num(_get(row, "power_units")), "drivers": _num(_get(row, "drivers")),
            "last_update": (_get(row, "updated") or "")[:10] or None,
            "match": "sure" if overlap == 1 and same_town else "likely"}


def safer_check(dot_number):
    """Confirm one DOT number on FMCSA SAFER with python-safer, if it is installed. Never raises."""
    try:
        from safer import CompanySnapshot
    except Exception:
        return None, "python-safer not installed (pip install python-safer), SAFER check skipped"
    try:
        snap = CompanySnapshot().get_by_usdot_number(int(dot_number))
        return {"power_units": _num(getattr(snap, "power_units", None)), "drivers": _num(getattr(snap, "drivers", None)),
                "status": getattr(snap, "operating_authority_status", None) or getattr(snap, "entity_type", None),
                "mcs_150_form_date": str(getattr(snap, "mcs_150_form_date", "") or "")[:10] or None}, None
    except Exception as e:  # SAFER is slow and often down, and its page layout changes
        return None, "SAFER check failed (%s); census data kept" % type(e).__name__


# ---------- vehicles: only what we can prove they drive ----------
# Three kinds of proof, strongest first:
#   1. FMCSA roadside inspections: every inspected unit lists its make and VIN (datasets fx4q-ay7w and
#      wt8s-2hbx on data.transportation.gov); the VIN is decoded with NHTSA's free vPIC API.
#   2. The business's own website naming a make and model (shown with the sentence it came from).
#   3. Retail customers only: what you pasted from FOCUS / Mastermind (current vehicle, trade-in).
#      Fleet never uses FOCUS / Mastermind.
# Nothing is guessed from the business type. Each vehicle is paired with a comparable Chevy from chevy_match.json.
INSPECTIONS_URL = "https://data.transportation.gov/resource/fx4q-ay7w.json"
UNITS_URL = "https://data.transportation.gov/resource/wt8s-2hbx.json"
VPIC_URL = "https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValues/%s?format=json"
CHEVY_MATCH = os.path.join(HERE, "chevy_match.json")
MAKES = {"chevrolet": "Chevrolet", "chevy": "Chevrolet", "gmc": "GMC", "ford": "Ford", "ram": "Ram", "dodge": "Dodge",
         "toyota": "Toyota", "nissan": "Nissan", "honda": "Honda", "jeep": "Jeep", "mercedes-benz": "Mercedes-Benz",
         "mercedes": "Mercedes-Benz", "isuzu": "Isuzu", "hino": "Hino", "fuso": "Fuso", "freightliner": "Freightliner",
         "international": "International", "hyundai": "Hyundai", "kia": "Kia", "volkswagen": "Volkswagen"}
MODEL_WORD = re.compile(
    r"^(f-?\d{3}|e-?\d{3}|transit|ranger|maverick|lightning|super|econoline|promaster|[1-6]500(hd)?|sprinter|metris|"
    r"nv\d{0,4}|tacoma|tundra|frontier|titan|gladiator|npr|nqr|nrr|silverado|express|colorado|tahoe|suburban|equinox|"
    r"traverse|trax|blazer|savana|sierra|canyon|yukon|expedition|explorer|escape|highlander|pilot|pathfinder|"
    r"cherokee|grand|rav4|cr-v|rogue|camry|accord|altima|fusion|corolla|civic|sonata|tucson|sportage|bronco|"
    r"odyssey|sienna|pacifica|caravan|carnival|atlas|telluride|compass|m2|cascadia|connect)$", re.I)
MAKE_RE = re.compile(r"(?:\b((?:19|20)\d\d)\s+)?\b(%s)\b[\s-]+((?:[A-Za-z0-9][\w-]*\s*){1,3})" % "|".join(
    sorted({w for k in MAKES for w in (k.upper(), k.title(), k.capitalize())} | {"Chevrolet", "Chevy", "GMC", "RAM"},
           key=len, reverse=True)))
TRAILER_MAKES = re.compile(r"wabash|great dane|utility|stoughton|hyundai translead|big tex|pj trailer|featherlite|"
                           r"sure-trac|carry-on|load trail|felling|cross country|interstate", re.I)


def chevy_rules():
    return [(re.compile(r["pattern"], re.I), r) for r in (read_json(CHEVY_MATCH, {}) or {}).get("rules", [])]


def chevy_match(text, rules=None):
    """The comparable Chevy for 'make model body', or None when nothing fits."""
    for rx, r in rules if rules is not None else chevy_rules():
        if rx.search(text or ""):
            return r
    return None


def scan_text(text, source, rules=None):
    """Make + model mentions in free text, each with the words around it as proof."""
    rules = rules if rules is not None else chevy_rules()
    found = []
    for m in MAKE_RE.finditer(text or ""):
        year, make, tail = m.group(1), MAKES[m.group(2).lower()], m.group(3).split()
        if not tail or not MODEL_WORD.match(tail[0]):
            continue
        tail = [t for t in tail[:3]]
        while tail and not (MODEL_WORD.match(tail[-1]) or re.match(r"^\d", tail[-1])):
            tail.pop()
        best = chevy_match("%s %s" % (make, " ".join(tail)), rules)
        while len(tail) > 1 and chevy_match("%s %s" % (make, " ".join(tail[:-1])), rules) is best:
            tail.pop()
        if best is None and make == "Chevrolet":
            best = chevy_match("chevrolet", rules)
        a, b = max(0, m.start() - 60), min(len(text), m.end() + 60)
        found.append(vehicle(make, " ".join(tail), year, source, " ".join(text[a:b].split()), rules=rules))
    return found


def vehicle(make, model, year, source, proof, body=None, vin=None, rules=None):
    name = " ".join(x for x in (year, make, model) if x)
    hit = chevy_match(" ".join(x for x in (make, model, body) if x), rules)
    return {"vehicle": name, "make": make, "model": model or None, "year": year or None, "vin": vin,
            "kind": hit["kind"] if hit else None, "source": source, "proof": proof,
            "chevy": hit["chevy"] if hit else ("ask what model it is" if not model else
                                               "no close Chevy match: ask the fleet manager")}


def soql(url, where, order=None, limit=50, select=None):
    """Socrata query. The ID columns are text in some exports and numbers in others, so try both."""
    tries = [where, re.sub(r"'(\d+)'", r"\1", where)]
    err = None
    for w in dict.fromkeys(tries):
        q = {"$where": w, "$limit": limit}
        if order:
            q["$order"] = order
        if select:
            q["$select"] = select
        try:
            return http_json(url + "?" + urllib.parse.urlencode(q))
        except Exception as e:  # a type mismatch comes back as HTTP 400
            err = e
    raise err


def decode_vin(vin):
    try:
        r = (http_json(VPIC_URL % urllib.parse.quote(vin)).get("Results") or [{}])[0]
    except Exception:
        return None
    if not r.get("Make"):
        return None
    return {"make": r["Make"].title() if r["Make"].isupper() and len(r["Make"]) > 3 else r["Make"],
            "model": r.get("Model") or None, "year": r.get("ModelYear") or None,
            "body": r.get("BodyClass") or "", "type": r.get("VehicleType") or ""}


def inspection_vehicles(dot_number, rules=None, max_inspections=30, max_vins=15):
    """Units seen at FMCSA roadside inspections for one DOT number, newest first, trailers left out."""
    insp = soql(INSPECTIONS_URL, "dot_number='%s'" % re.sub(r"\D", "", str(dot_number)), order="insp_date DESC",
                limit=max_inspections, select="inspection_id,insp_date")
    dates = {str(r.get("inspection_id")): (r.get("insp_date") or "")[:10] for r in insp if r.get("inspection_id")}
    if not dates:
        return []
    ids = ",".join("'%s'" % re.sub(r"\D", "", i) for i in dates)
    units = soql(UNITS_URL, "inspection_id in(%s)" % ids, limit=200)
    out, seen = [], set()
    for u in sorted(units, key=lambda u: dates.get(str(u.get("inspection_id")), ""), reverse=True):
        make = (u.get("insp_unit_make") or "").strip()
        vin = (u.get("insp_unit_vehicle_id_number") or "").strip().upper()
        key = vin or make.lower()
        if not make and not vin or key in seen or TRAILER_MAKES.search(make):
            continue
        seen.add(key)
        when = dates.get(str(u.get("inspection_id")), "")
        proof = "FMCSA roadside inspection %s%s" % (when, (", VIN " + vin) if vin else "")
        dec = decode_vin(vin) if vin and len(vin) == 17 and len(out) < max_vins else None
        if dec and re.search(r"trailer", dec["type"] + " " + dec["body"], re.I):
            continue
        if dec:
            out.append(vehicle(dec["make"], dec["model"], dec["year"], "FMCSA inspection", proof, dec["body"], vin,
                               rules))
        else:
            out.append(vehicle(MAKES.get(make.lower(), make.title()), None, None, "FMCSA inspection", proof,
                               vin=vin or None, rules=rules))
    return out


def http_text(url, timeout=12, limit=400000):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (outbound-desk)"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(limit).decode("utf-8", "replace")


def website_vehicles(url, rules=None, growth=None):
    """Vehicles named on their website. Pass a list as growth to collect hiring / new-location lines too."""
    if not url:
        return []
    url = url if re.match(r"https?://", url) else "https://" + url
    html = http_text(url)
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"&nbsp;|&#160;", " ", text)
    if growth is not None:
        m = GROW_RE.search(text)
        if m:
            bit = re.sub(r"\s+", " ", text[max(0, m.start() - 60):m.end() + 60]).strip()
            growth.append({"why": 'website says "%s"' % bit, "source": url})
    return [dict(v, proof='%s says: "%s"' % (url, v["proof"])) for v in scan_text(text, "their website", rules)]


def pasted_vehicles(prof, rules=None):
    return scan_text(prof.get("current_vehicles") or "", "your notes (FOCUS / Mastermind)", rules)


def all_vehicles(prof):
    """Every vehicle with proof, one entry per vehicle. Fleet uses only inspections and the website;
    FOCUS / Mastermind notes count only for retail customers."""
    rules = chevy_rules()
    out, seen = [], set()
    pasted = pasted_vehicles(prof, rules) if prof.get("segment") == "retail" else []
    for v in (prof.get("vehicles") or []) + pasted:
        key = v.get("vin") or (v["source"], v["vehicle"].lower())
        if key not in seen:
            seen.add(key)
            out.append(v)
    return out


def find_vehicles(prof, growth=None):
    """Look up FMCSA inspections (if there is a DOT number) and the website. Returns (vehicles, problems)."""
    rules, found, problems = chevy_rules(), [], []
    dot = (prof.get("fmcsa") or {}).get("dot_number")
    if dot and (prof.get("fmcsa") or {}).get("match") in ("sure", "likely"):
        try:
            found += inspection_vehicles(dot, rules)
        except Exception as e:
            problems.append("inspection lookup failed (%s)" % e.__class__.__name__)
    if prof.get("website"):
        try:
            found += website_vehicles(prof["website"], rules, growth)
        except Exception as e:
            problems.append("website not readable (%s)" % e.__class__.__name__)
    return found, problems


def vehicle_summary(vs):
    """('Ford Transit (2), Ram 2500', 'Express Cargo for the Ford Transit; ...', 'proof; proof')"""
    counts = {}
    for v in vs:
        name = " ".join(x for x in (v["make"], v["model"]) if x)
        counts.setdefault(name, [0, v])[0] += 1
    found = ", ".join("%s%s" % (n, " (%d)" % c if c > 1 else "") for n, (c, _) in counts.items())
    chevy = "; ".join("%s: %s" % (n, v["chevy"]) for n, (c, v) in counts.items() if v["make"] != "Chevrolet")
    proof = "; ".join("%s: %s" % (v["vehicle"], v["proof"]) for v in vs)
    return found, chevy, proof


def enrich_profile(p, pid, use_safer=True, when=None):
    """USDOT census lookup, then the vehicles we can prove they drive (inspections, website)."""
    prof = load_profile(p, pid)
    company = prof.get("company")
    if not company:
        return "%s: no business name, nothing to look up" % pid
    when = when or datetime.date.today().isoformat()
    msg = ""
    try:
        hit = census_lookup(company, prof.get("city"))
    except Exception as e:
        hit = False
        msg = "%s: USDOT lookup failed (%s), try again later" % (pid, e.__class__.__name__)
    if hit is None:
        prof["fmcsa"] = {"match": "none", "checked": when}
        msg = "%s: no USDOT registration found (many small fleets under 10,001 lbs don't need one)" % pid
    elif hit:
        hit["checked"] = when
        extra = ""
        if use_safer and hit["dot_number"]:
            snap, why = safer_check(hit["dot_number"])
            if snap:
                hit["safer"] = snap
                for k in ("power_units", "drivers"):
                    if snap.get(k) is not None:
                        hit[k] = snap[k]
            elif why:
                extra = "; " + why
        before = (prof.get("fmcsa") or {}).get("power_units")
        if before is not None and hit.get("power_units") is not None and hit["power_units"] > before:
            prof["dot_growth"] = {"why": "DOT trucks went from %s to %s" % (before, hit["power_units"]),
                                  "date": when}
        prof["fmcsa"] = hit
        if hit["power_units"] and not prof.get("fleet_size"):
            prof["fleet_size"] = str(hit["power_units"])
        msg = "%s: USDOT %s (%s match), %s power units, %s drivers, last updated %s%s" % (
            pid, hit["dot_number"], hit["match"], hit["power_units"], hit["drivers"], hit["last_update"] or "?", extra)
    growth = []
    found, problems = find_vehicles(prof, growth)
    dg = prof.get("dot_growth")
    if dg and dg.get("date", "") >= (datetime.date.fromisoformat(when[:10]) - datetime.timedelta(days=365)).isoformat():
        growth.insert(0, dg)
    prof["growth"] = growth
    prof["vehicles"] = found
    prof["vehicles_checked"] = when
    write_json(profile_path(p, pid), prof)
    names = vehicle_summary(all_vehicles(prof))[0]
    msg += ". Vehicles with proof: %s" % (names or "none found")
    if problems:
        msg += " (%s)" % "; ".join(problems)
    return msg


def cmd_enrich(p, a):
    ids = [a.id] if a.id else sorted(f[:-5] for f in os.listdir(p["profiles"]) if f.endswith(".json")) \
        if os.path.isdir(p["profiles"]) else []
    for pid in ids:
        prof = load_profile(p, pid)
        if not a.id and not a.refresh and prof.get("fmcsa"):
            continue
        print(enrich_profile(p, pid, use_safer=not a.no_safer))


def cmd_note(p, a):
    prof = load_profile(p, a.id)
    when = a.at or datetime.date.today().isoformat()
    prof["notes"].append({"source": a.source, "date": when, "text": a.text})
    if a.source.lower().startswith("last30days"):
        prof["recent_news"] = {"date": when, "text": a.text}
    write_json(profile_path(p, a.id), prof)
    print("Noted on %s." % a.id)


def cmd_consent(p, a):
    prof = load_profile(p, a.id)
    if a.dnc_checked:
        prof["consent"]["dnc_checked"] = a.dnc_checked
    if a.sms:
        prof["consent"]["sms"] = a.sms
    if a.no_sms:
        prof["consent"]["sms"] = None
    if a.email_status:
        prof["consent"]["email_status"] = a.email_status
    write_json(profile_path(p, a.id), prof)
    print("Consent for %s: %s" % (a.id, json.dumps(prof["consent"])))


def cmd_show(p, a):
    prof = load_profile(p, a.id)
    for k in PROFILE_FIELDS + ("segment",):
        if prof.get(k):
            print("%-17s %s" % (k, prof[k]))
    print("%-17s %s" % ("consent", json.dumps(prof["consent"])))
    vs = all_vehicles(prof)
    print("\nVehicles we have proof of%s:" % ((" (checked %s)" % prof["vehicles_checked"])
                                            if prof.get("vehicles_checked") else ""))
    if not vs:
        print("  none yet. Ask what they drive; don't guess.")
    for v in vs:
        print("  %-34s -> %s" % (v["vehicle"], "already Chevrolet" if v["make"] == "Chevrolet" else "Chevy: " + v["chevy"]))
        print("  %-34s    proof: %s" % ("", v["proof"]))
    print()
    for c in prof["conflicts"]:
        print("CHECK %s: kept %r, %s says %r" % (c["field"], c["kept"], c["source"], c["other"]))
    for n in prof["notes"]:
        print("note [%s %s] %s" % (n["source"], n["date"], n["text"]))
    print("sources: " + ", ".join("%s (%s)" % (s["source"], s["date"]) for s in prof["sources"]))


def cmd_plan(p, a, segments):
    prof = load_profile(p, a.id)
    hit = on_dnc(p, prof)
    if hit:
        raise DeskError("Not planned: %s is on the do-not-contact list (%s)." % (a.id, hit.get("said")))
    seq_path = os.path.join(p["sequences"], a.id + ".json")
    old = read_json(seq_path)
    if old and old["status"] == "active" and not a.replace:
        raise DeskError("%s already has a sequence running. Use --replace to rebuild the steps you haven't done." % a.id)
    start = datetime.date.fromisoformat(a.start) if a.start else datetime.date.today()
    s = settings(p)
    refollow = getattr(a, "refollow", False)
    if refollow and (old is None or old["status"] != "archived"):
        raise DeskError("%s has no finished sequence to follow up on." % a.id)
    steps = build_plan(prof, segments, read_json(SEQUENCE), s, start, a.offer,
                       "refollow_steps" if refollow else None)
    if not steps:
        raise DeskError("No steps: the profile needs at least an email or a phone number.")
    if old and old["status"] == "active":
        done = [st for st in old["steps"] if st["status"] != "pending"]
        steps = done + [st for st in steps if st["day"] > max([d["day"] for d in done] or [-1])]
        for i, st in enumerate(steps, 1):
            st["n"] = i
    if refollow:  # keep the earlier round's history
        write_json(os.path.join(p["sequences"], "%s.round%d.json" % (a.id, old.get("round", 1))), old)
    rnd = (old.get("round", 1) + 1) if refollow else (old.get("round", 1) if old and old["status"] == "active" else 1)
    seq = {"id": a.id, "start": start.isoformat(), "status": "active", "outcome": None, "ended": None,
           "segment": prof["segment"], "steps": steps, "log": [], "round": rnd}
    write_json(seq_path, seq)
    prof["status"] = "active"
    write_json(profile_path(p, a.id), prof)
    save_active(p, prof, seq)
    print("%s for %s (%s), %d steps:" % ("Re-follow-up (round %d)" % rnd if refollow else "Sequence",
                                         prof.get("name") or a.id, segments[prof["segment"]]["label"], len(steps)))
    for st in steps:
        print("  %d. %s  %-8s %s%s" % (st["n"], st["due"], st["channel"], st["purpose"],
                                       ("  [fill: %s]" % ", ".join(st["missing"])) if st["missing"] else ""))
    if not prof["consent"].get("sms"):
        print("No text messages: there's no written consent to texts on file (TCPA).")
    if (prof.get("phone") or prof.get("mobile")) and not prof["consent"].get("dnc_checked"):
        print("Before the first call: check the number on the National and NJ Do Not Call lists, then run "
              "desk.py consent --id %s --dnc-checked <date>." % a.id)


def load_seq(p, pid):
    seq = read_json(os.path.join(p["sequences"], pid + ".json"))
    if not seq or seq["status"] != "active":
        raise DeskError("%s has no active sequence." % pid)
    return seq


def cmd_due(p, a):
    today = a.today or datetime.date.today().isoformat()
    rows = read_csv(p["active"])
    groups = {"DUE NOW": [], "YOUR TURN (they replied)": [], "COMING UP": []}
    for r in rows:
        if r["status"] == "your-turn":
            groups["YOUR TURN (they replied)"].append(r)
        elif r["next_due"] and r["next_due"] <= today:
            groups["DUE NOW"].append(r)
        else:
            groups["COMING UP"].append(r)
    for g, items in groups.items():
        print("%s (%d)" % (g, len(items)))
        for r in items:
            print("  %-22s %-28s step %s/%s %-8s %s" % (r["id"], (r["company"] or "")[:28], r["next_step"] or "-",
                                                     r["total_steps"], r["next_channel"], r["next_due"]))
    back = refollow_due(p, today)
    print("RE-FOLLOW-UP DUE (3 months since their last sequence) (%d)" % len(back))
    for r in back:
        print("  %-22s %-28s round %s ended %s  -> desk.py plan --id %s --refollow" % (
            r["id"], (r["company"] or "")[:28], int(r.get("round") or 1) + 1, r["ended"], r["id"]))
    print("%d past prospects in the archive." % len(read_csv(p["archive"])))


def cmd_next(p, a):
    seq = load_seq(p, a.id)
    prof = load_profile(p, a.id)
    st = next_step(seq)
    if st is None:
        print("No steps left.")
        return
    print("Step %d of %d, %s, due %s: %s" % (st["n"], len(seq["steps"]), st["channel"], st["due"], st["purpose"]))
    print("To: %s" % (st["to"] or "[fill: %s]" % st["channel"]))
    if st["channel"] == "call" and not prof["consent"].get("dnc_checked"):
        print("WAIT: check this number on the National and NJ Do Not Call lists first.")
    if st["subject"]:
        print("Subject: %s" % st["subject"])
    print()
    print(st["body"])


def cmd_done(p, a):
    seq = load_seq(p, a.id)
    prof = load_profile(p, a.id)
    if on_dnc(p, prof):
        raise DeskError("Not logged: %s is on the do-not-contact list." % a.id)
    st = next((s for s in seq["steps"] if s["n"] == a.step), None)
    if st is None or st["status"] != "pending":
        raise DeskError("Step %s isn't a pending step for %s." % (a.step, a.id))
    if st["channel"] in NEEDS_YES:
        ok, why = parse_yes(a.approval)
        if not ok:
            raise DeskError("Not logged: %s." % why)
        text = open(a.text_file, encoding="utf-8").read() if a.text_file else st["body"]
        if "[fill:" in text:
            raise DeskError("Not logged: the message still has a [fill: ...] in it. Pass the final text with --text-file.")
        st["body"] = text
    if st["channel"] == "text" and not prof["consent"].get("sms"):
        raise DeskError("Not logged: no written consent to texts on file.")
    if st["channel"] == "call" and not prof["consent"].get("dnc_checked"):
        raise DeskError("Not logged: check the Do Not Call lists first (desk.py consent --dnc-checked).")
    when = a.at or datetime.datetime.now().strftime("%Y-%m-%dT%H:%M")
    st.update(status="done", done_at=when, approval=a.approval, result=a.result)
    write_json(os.path.join(p["sequences"], a.id + ".json"), seq)
    if next_step(seq) is None:
        print("Step %d logged. That was the last step." % st["n"])
        print(archive(p, a.id, "completed-no-reply", when[:10], note=a.result or ""))
        return
    save_active(p, prof, seq)
    nx = next_step(seq)
    print("Step %d logged. Next: step %d, %s, due %s." % (st["n"], nx["n"], nx["channel"], nx["due"]))


def cmd_skip(p, a):
    seq = load_seq(p, a.id)
    prof = load_profile(p, a.id)
    st = next((s for s in seq["steps"] if s["n"] == a.step and s["status"] == "pending"), None)
    if st is None:
        raise DeskError("Step %s isn't a pending step for %s." % (a.step, a.id))
    st.update(status="skipped", result=a.why)
    write_json(os.path.join(p["sequences"], a.id + ".json"), seq)
    if next_step(seq) is None:
        print(archive(p, a.id, "completed-no-reply", datetime.date.today().isoformat(), note=a.why or ""))
        return
    save_active(p, prof, seq)
    print("Skipped step %d." % st["n"])


def cmd_reply(p, a):
    seq = load_seq(p, a.id)
    prof = load_profile(p, a.id)
    when = (a.at or datetime.date.today().isoformat())[:10]
    seq["log"].append({"date": when, "direction": "in", "text": a.text})
    write_json(os.path.join(p["sequences"], a.id + ".json"), seq)
    if STOP_RE.search(a.text):
        add_dnc(p, prof, a.text, when)
        print("They asked to stop. Added to do-not-contact for good.")
        print(archive(p, a.id, "opted-out", when, note=a.text[:120]))
    elif NO_RE.search(a.text):
        print("That reads as a no. The sequence stops here.")
        print(archive(p, a.id, "not-interested", when, note=a.text[:120]))
    else:
        seq["status"] = "active"
        prof_row = active_row(prof, seq)
        prof_row["status"] = "your-turn"
        rows = [r for r in read_csv(p["active"]) if r["id"] != a.id] + [prof_row]
        write_csv(p["active"], ACTIVE_COLS, rows)
        print("They replied, so it's your turn: answer them yourself, no more automatic steps.")
        print("When it lands, run: desk.py archive --id %s --outcome appointment-set (or sold, recontact-later...)" % a.id)


def cmd_archive(p, a):
    print(archive(p, a.id, a.outcome, a.at or datetime.date.today().isoformat(), note=a.note or "",
                  recontact=a.recontact or ""))


def cmd_list(p, a):
    if a.archive:
        rows = read_csv(p["archive"])
        for r in rows:
            print("%-22s %-28s %-10s %-10s %-19s %s" % (r["id"], (r["company"] or "")[:28], r["started"], r["ended"],
                                                       r["outcome"], r["recontact"]))
        print("%d past prospects." % len(rows))
    else:
        rows = read_csv(p["active"])
        for r in rows:
            print("%-22s %-28s step %s/%s next %s %s [%s]" % (r["id"], (r["company"] or "")[:28], r["next_step"],
                                                              r["total_steps"], r["next_channel"], r["next_due"],
                                                              r["status"]))
        print("%d active." % len(rows))


SHEET_TABS = (("Active", "active", ACTIVE_COLS), ("Archive", "archive", ARCHIVE_COLS),
              ("Do Not Contact", "dnc", DNC_COLS))


def sheets_payload(p, mark=False):
    """The CSVs as 2D arrays, one per tab, starting at A1. Each tab is padded with blank rows down to the
    longest it was at the last sync, so rows that moved to the archive don't linger on the Active tab."""
    s = read_json(p["settings"], {}) or {}
    last = s.get("sheet_rows", {})
    tabs = []
    for tab, key, cols in SHEET_TABS:
        rows = [cols] + [[r.get(c, "") for c in cols] for r in read_csv(p[key])]
        height = len(rows)
        rows += [[""] * len(cols) for _ in range(max(0, last.get(tab, 0) - height))]
        tabs.append({"sheet": tab, "range": "A1", "data": rows})
        last[tab] = height
    if mark:
        s["sheet_rows"] = last
        write_json(p["settings"], s)
    return {"spreadsheet_id": s.get("sheet_id"), "tabs": tabs}


NOTION_DBS = ("page", "active", "archive", "dnc", "touches", "master")


def _num(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _date(props, name, v):
    if v:
        props["date:%s:start" % name] = v[:10]
        props["date:%s:is_datetime" % name] = 0


def touches(p):
    """Every step that went out and every reply that came in, across active and archived sequences."""
    out = []
    folder = p["sequences"]
    for f in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        seq = read_json(os.path.join(folder, f))
        pid = seq["id"]
        rnd = seq.get("round", 1)
        tag = "%s#" % pid if rnd == 1 else "%s#r%d-" % (pid, rnd)
        for st in seq["steps"]:
            if st["status"] in ("done", "skipped"):
                out.append({"key": "%s%d" % (tag, st["n"]), "desk_id": pid, "archived": seq["status"] == "archived",
                            "props": {"Touch": "%s, step %d: %s" % (pid, st["n"], st["purpose"]),
                                      "Step": st["n"], "Channel": st["channel"],
                                      "Result": st["result"] or ("skipped" if st["status"] == "skipped" else "sent"),
                                      "Subject": st["subject"] or "", "Message": (st["body"] or "")[:1900]},
                            "date": st["done_at"]})
        for i, r in enumerate(seq.get("log", []), 1):
            out.append({"key": "%sin%d" % (tag, i), "desk_id": pid, "archived": seq["status"] == "archived",
                        "props": {"Touch": "%s replied" % pid, "Channel": "reply in", "Result": "their reply",
                                  "Message": r["text"][:1900]}, "date": r["date"]})
    for t in out:
        t["props"]["Touch key"] = t["key"]
        t["props"]["Desk ID"] = t["desk_id"]
        _date(t["props"], "Date", t.pop("date"))
    return out


def notion_payload(p):
    s = read_json(p["settings"], {}) or {}
    active = []
    for r in read_csv(p["active"]):
        props = {"Name": r["name"] or r["id"], "Desk ID": r["id"], "Company": r["company"], "Segment": r["segment"],
                 "Status": "Your turn" if r["status"] == "your-turn" else "Active", "Next step": _num(r["next_step"]),
                 "Next channel": r["next_channel"] or None, "Steps done": _num(r["steps_done"]),
                 "Total steps": _num(r["total_steps"]), "Email": r["email"] or None, "Phone": r["phone"] or None}
        _date(props, "Next due", r["next_due"])
        _date(props, "Started", r["started"])
        prof = read_json(os.path.join(p["profiles"], r["id"] + ".json"), {}) or {}
        fm = prof.get("fmcsa") or {}
        if fm.get("dot_number"):
            props.update({"DOT number": str(fm["dot_number"]), "Power units": fm.get("power_units"),
                          "Drivers": fm.get("drivers"), "DOT match": fm.get("match")})
            _date(props, "DOT last update", fm.get("last_update"))
        found, chevy, proof = vehicle_summary(all_vehicles(prof))
        if found:
            props.update({"Vehicles found": found, "Chevy comparable": chevy[:1900] or "already Chevrolet",
                          "Vehicle proof": proof[:1900]})
        if prof.get("recent_news"):
            props["Recent news"] = prof["recent_news"]["text"][:1900]
        if prof.get("segment") != "retail":
            props["Tier"], props["Tier why"] = fleet_tier(prof)
            props["Tier why"] = props["Tier why"][:1900]
        seq = read_json(os.path.join(p["sequences"], r["id"] + ".json"), {}) or {}
        props["Round"] = seq.get("round", 1)
        active.append(props)
    archive = []
    for r in read_csv(p["archive"]):
        props = {"Name": r["name"] or r["id"], "Desk ID": r["id"], "Company": r["company"], "Segment": r["segment"],
                 "Outcome": r["outcome"], "Steps done": _num(r["steps_done"]), "Total steps": _num(r["total_steps"]),
                 "Note": r["note"], "Email": r["email"] or None, "Phone": r["phone"] or None,
                 "Round": _num(r.get("round")) or 1}
        prof = read_json(os.path.join(p["profiles"], r["id"] + ".json"), {}) or {}
        if prof and prof.get("segment") != "retail":
            props["Tier"] = fleet_tier(prof)[0]
        for col, name in (("started", "Started"), ("ended", "Ended"), ("recontact", "Re-contact")):
            _date(props, name, r[col])
        archive.append(props)
    dnc = []
    for r in read_csv(p["dnc"]):
        props = {"Name": r["name"] or r["email"] or r["phone"], "Company": r["company"], "Email": r["email"] or None,
                 "Phone": r["phone"] or None, "What they said": r["said"]}
        _date(props, "Date", r["date"])
        dnc.append(props)
    master = []
    for r in read_csv(master_path(p)):
        props = {"Business": r["Business"], "Desk ID": r["Desk ID"], "Pull order": _num(r.get("Pull order")),
                 "Category rank": _num(r.get("Category rank")), "Source": r.get("Source") or None,
                 "Tier": r["Tier"] or None,
                 "Tier why": (r["Tier why"] or "")[:1900], "Status": r["Status"] or None,
                 "Category": r["Category"] or None, "Town": r["Town"] or None, "Miles": _f(r["Miles"], None),
                 "Phone": r["Phone"] or None, "Email": r["Email"] or None, "Website": r["Website"] or None,
                 "DOT number": r["DOT number"] or None, "Trucks": _num(r["Trucks"]), "Drivers": _num(r["Drivers"]),
                 "Vehicles found": r["Vehicles found"] or None, "Chevy comparable": (r["Chevy comparable"] or "")[:1900],
                 "Vehicle proof": (r["Vehicle proof"] or "")[:1900]}
        _date(props, "Found", r["Found"])
        _date(props, "Pulled", r["Pulled"])
        master.append(props)
    return {"notion": s.get("notion", {}), "active": active, "archive": archive, "do_not_contact": dnc,
            "master": master,
            "touches": touches(p), "active_ids": [r["Desk ID"] for r in active]}


def cmd_notion(p, a):
    payload = notion_payload(p)
    if not payload["notion"].get("active"):
        print("No Notion databases saved yet: desk.py setup --notion active=<collection id> archive=... dnc=... "
              "touches=... page=<page id>.", file=sys.stderr)
    print(json.dumps(payload, indent=1, ensure_ascii=False))


TITLE_COLS = ("title", "name", "company", "business", "business name", "domain")
SKIP_COLS = {"popular_times", "images", "user_reviews", "user_reviews_extended", "reviews_per_rating", "open_hours",
             "review_collection", "thumbnail", "street_view_url", "complete_address", "owner", "about",
             "credit_cards_accepted", "reservations", "order_online", "menu", "input_id", "data_id", "cid"}
MAX_COLS = 25


SELECT_COLORS = ("blue", "green", "orange", "purple", "yellow", "pink", "brown", "red", "gray", "default")


def _col_type(name, values):
    n = name.lower()
    vals = [v for v in values if v]
    opts = sorted(set(vals))
    if n in ("category", "segment", "town", "tier", "batch", "source", "status") and 0 < len(opts) <= 100:
        return "SELECT(%s)" % ", ".join("'%s':%s" % (o.replace("'", "").replace(",", ""),
                                                     SELECT_COLORS[i % len(SELECT_COLORS)])
                                        for i, o in enumerate(opts))
    if "email" in n:
        return "EMAIL"
    if "phone" in n or n in ("tel", "mobile", "cell"):
        return "PHONE_NUMBER"
    if n in ("website", "link", "url", "linkedin", "reviews_link") or n.endswith("_url"):
        return "URL"
    if vals and "number" not in n and all(re.match(r"^-?\d+(\.\d+)?$", v) for v in vals):
        return "NUMBER"
    return "RICH_TEXT"


def table_payload(path, name, limit=None):
    """A lead list CSV as a Notion database: a CREATE TABLE schema and one property map per row.
    Columns full of JSON blobs (photos, review dumps, opening hours) are left out."""
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    if limit:
        rows = rows[:limit]
    cols = [c for c in (rows[0].keys() if rows else []) if c and c.strip().lower() not in SKIP_COLS]
    cols = [c for c in cols if not any((r.get(c) or "").lstrip()[:1] in ("[", "{") for r in rows)]
    title = next((c for c in cols if c.strip().lower() in TITLE_COLS), cols[0] if cols else "Name")
    others = [c for c in cols if c != title][:MAX_COLS - 1]
    types = {c: _col_type(c, [(r.get(c) or "").strip() for r in rows]) for c in others}

    def prop(c):
        return "Row id" if c.strip().lower() in ("id", "url") else c.strip()[:50]
    schema = ", ".join(['"%s" TITLE' % prop(title)] + ['"%s" %s' % (prop(c), types[c]) for c in others])
    out = []
    for r in rows:
        props = {prop(title): (r.get(title) or "").strip()[:200] or "(no name)"}
        for c in others:
            v = (r.get(c) or "").strip()
            if not v:
                continue
            if types[c] == "NUMBER":
                props[prop(c)] = float(v) if "." in v else int(v)
            elif types[c].startswith("SELECT"):
                props[prop(c)] = v.replace("'", "").replace(",", "")
            elif types[c] == "EMAIL":
                em = EMAIL_RE.search(v)
                if em:
                    props[prop(c)] = em.group(0).lower()
            else:
                props[prop(c)] = v[:1900]
        out.append(props)
    return {"title": name, "schema": "CREATE TABLE (%s)" % schema, "rows": out, "row_count": len(out),
            "left_out": [c for c in (rows[0].keys() if rows else []) if c not in cols]}


def cmd_table(p, a):
    s = read_json(p["settings"], {}) or {}
    payload = table_payload(a.file, a.name, a.limit)
    payload["parent_page"] = (s.get("notion") or {}).get("page")
    print(json.dumps(payload, indent=1, ensure_ascii=False))


def cmd_sheets(p, a):
    payload = sheets_payload(p, mark=a.mark_synced)
    if not payload["spreadsheet_id"]:
        print("No Google Sheet yet: create one, then desk.py setup --sheet-id <the long id in its URL>.",
              file=sys.stderr)
    print(json.dumps(payload, indent=1, ensure_ascii=False))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", default="closer", help="where the files live (default ./closer)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("setup")
    for k in ("name", "dealership", "address", "phone", "offer"):
        s.add_argument("--" + k)
    s.add_argument("--sheet-id", help="the Google Sheet that mirrors your lists (the long id in its URL)")
    s.add_argument("--notion", nargs="+", metavar="NAME=ID",
                   help="the Notion page and database ids: page=... active=... archive=... dnc=... touches=...")
    s = sub.add_parser("add")
    s.add_argument("--id")
    s.add_argument("--source", required=True, help='where you copied it from, e.g. "CRM lead", "LinkedIn"')
    s.add_argument("--paste-file", help="text file with the paste (or - for stdin)")
    s.add_argument("--json", help="fields Claude already pulled out, as JSON")
    s.add_argument("--segment")
    s.add_argument("--at")
    s = sub.add_parser("import")
    s.add_argument("--no-enrich", action="store_true", help="skip the USDOT lookup")
    s.add_argument("--no-safer", action="store_true")
    s.add_argument("--file", required=True)
    s.add_argument("--source", default="lead list")
    s.add_argument("--limit", type=int)
    s.add_argument("--at")
    fs = sub.add_parser("fleet-search", help="the once- or twice-a-month search for fleet businesses")
    fsub = fs.add_subparsers(dest="fleet_cmd", required=True)
    for name in ("run", "start"):
        f = fsub.add_parser(name)
        f.add_argument("--radius", type=float, help="miles from the dealership (default in fleet_search.json)")
        f.add_argument("--categories", nargs="+", help="only these segments, e.g. landscaping construction")
        f.add_argument("--part", help="1/4, 2/4...: run a batch of the towns (smaller, steadier runs)")
        f.add_argument("--at")
        if name == "run":
            f.add_argument("--source", help="usdot,places (default) or scraper (the old Google Maps scraper)")
            f.add_argument("--scraper", help="path to the google-maps-scraper program (with --source scraper)")
            f.add_argument("--dry-run", action="store_true")
            f.add_argument("--no-enrich", action="store_true")
            f.add_argument("--no-safer", action="store_true")
            f.add_argument("--take", type=int, help="how many to mark This week (default batch.pull_size)")
    f = fsub.add_parser("month", help="the monthly search: whole area, checked 10 at a time, into the master list")
    f.add_argument("--radius", type=float)
    f.add_argument("--categories", nargs="+")
    f.add_argument("--batch-size", type=int, help="businesses checked per batch (default 10)")
    f.add_argument("--folder", help="finish an earlier run that stopped partway (its closer/fleet_search/<date>)")
    f.add_argument("--dry-run", action="store_true")
    f.add_argument("--no-enrich", action="store_true")
    f.add_argument("--no-safer", action="store_true")
    f.add_argument("--at")
    f = fsub.add_parser("finish")
    f.add_argument("--take", type=int, help="how many to mark This week (default batch.pull_size)")
    f.add_argument("--folder", required=True, help="the closer/fleet_search/<date> folder")
    f.add_argument("--radius", type=float)
    f.add_argument("--no-enrich", action="store_true")
    f.add_argument("--no-safer", action="store_true")
    f.add_argument("--at")
    s = sub.add_parser("pull", help="move leads from the master list into sequences, keeping the tier mix")
    s.add_argument("--count", type=int, help="how many (default batch.pull_size, 100)")
    s.add_argument("--start", help="first day of their sequences (default today)")
    s = sub.add_parser("enrich")
    s.add_argument("--id", help="one profile; leave out to look up every profile not checked yet")
    s.add_argument("--refresh", action="store_true", help="look up again even if checked before")
    s.add_argument("--no-safer", action="store_true")
    s = sub.add_parser("note")
    s.add_argument("--id", required=True)
    s.add_argument("--source", required=True, help='e.g. "last30days"')
    s.add_argument("--text", required=True)
    s.add_argument("--at")
    s = sub.add_parser("consent")
    s.add_argument("--id", required=True)
    s.add_argument("--dnc-checked", help="date you checked the National and NJ Do Not Call lists")
    s.add_argument("--sms", help='where they gave written consent to texts, e.g. "opted in on credit app 2026-12-01"')
    s.add_argument("--no-sms", action="store_true")
    s.add_argument("--email-status", choices=("safe", "risky", "invalid", "unknown"),
                   help="result from check-if-email-exists; invalid drops the email steps")
    s = sub.add_parser("show")
    s.add_argument("--id", required=True)
    s = sub.add_parser("plan")
    s.add_argument("--id", required=True)
    s.add_argument("--start")
    s.add_argument("--offer", help="an offer the sales manager approved, word for word")
    s.add_argument("--replace", action="store_true")
    s.add_argument("--refollow", action="store_true",
                   help="fleet: the short 3-month re-follow-up after a sequence ended with no reply")
    s = sub.add_parser("due")
    s.add_argument("--today")
    s = sub.add_parser("next")
    s.add_argument("--id", required=True)
    s = sub.add_parser("done")
    s.add_argument("--id", required=True)
    s.add_argument("--step", type=int, required=True)
    s.add_argument("--approval", help="your yes, word for word (emails, texts, LinkedIn)")
    s.add_argument("--text-file", help="the final text that went out")
    s.add_argument("--result", help='for calls: "voicemail", "talked: call back in March"...')
    s.add_argument("--at")
    s = sub.add_parser("skip")
    s.add_argument("--id", required=True)
    s.add_argument("--step", type=int, required=True)
    s.add_argument("--why")
    s = sub.add_parser("reply")
    s.add_argument("--id", required=True)
    s.add_argument("--text", required=True)
    s.add_argument("--at")
    s = sub.add_parser("archive")
    s.add_argument("--id", required=True)
    s.add_argument("--outcome", required=True, choices=OUTCOMES)
    s.add_argument("--note")
    s.add_argument("--recontact", help="a date to try again, e.g. 2027-03-01")
    s.add_argument("--at")
    s = sub.add_parser("list")
    s.add_argument("--archive", action="store_true")
    sub.add_parser("notion")
    s = sub.add_parser("table")
    s.add_argument("--file", required=True)
    s.add_argument("--name", required=True, help='the new database name, e.g. "Landscapers, Freehold, Dec 2026"')
    s.add_argument("--limit", type=int)
    s = sub.add_parser("sheets")
    s.add_argument("--mark-synced", action="store_true", help="run this after the Sheet was written")
    a = ap.parse_args(argv)
    p = paths(a.dir)
    segments = read_json(SEGMENTS)
    try:
        {"setup": lambda: cmd_setup(p, a), "add": lambda: cmd_add(p, a, segments),
         "consent": lambda: cmd_consent(p, a), "import": lambda: cmd_import(p, a, segments),
         "enrich": lambda: cmd_enrich(p, a),
         "fleet-search": lambda: {"run": lambda: cmd_fleet_run(p, a, segments), "start": lambda: cmd_fleet_start(p, a),
                                  "month": lambda: cmd_fleet_month(p, a, segments),
                                  "finish": lambda: cmd_fleet_finish(p, a, segments)}[a.fleet_cmd](),
         "pull": lambda: cmd_pull(p, a, segments), "note": lambda: cmd_note(p, a), "show": lambda: cmd_show(p, a),
         "plan": lambda: cmd_plan(p, a, segments), "due": lambda: cmd_due(p, a), "next": lambda: cmd_next(p, a),
         "done": lambda: cmd_done(p, a), "skip": lambda: cmd_skip(p, a), "reply": lambda: cmd_reply(p, a),
         "archive": lambda: cmd_archive(p, a), "list": lambda: cmd_list(p, a),
         "sheets": lambda: cmd_sheets(p, a), "notion": lambda: cmd_notion(p, a),
         "table": lambda: cmd_table(p, a)}[a.cmd]()
    except DeskError as e:
        print(e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
