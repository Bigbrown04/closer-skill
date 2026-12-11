#!/usr/bin/env python3
"""Outbound Desk: paste what you know about a customer, get one profile, a tailored outbound sequence,
a daily to-do list, and an archive of every past prospect. Standard library only. It drafts; it never sends.

  setup     your name, dealership, address, phone (goes in every email footer)
  add       turn pasted text (CRM lead page, LinkedIn, Google Maps, an email...) into a customer profile.
            Run it again with the same --id to merge more pastes into the same profile.
  import    turn a lead list CSV (Google Maps scraper results.csv, /prospector leads.csv) into profiles
  fleet-search run   the monthly fleet search in one go: Google Maps searches for fleet businesses in every
            town within 30 miles, then import, USDOT truck lookup and a list sorted by category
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
import csv
import datetime
import importlib.util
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
                "total_steps", "outcome", "recontact", "note"]
DNC_COLS = ["email", "phone", "name", "company", "date", "said"]
OUTCOMES = ("completed-no-reply", "not-interested", "opted-out", "appointment-set", "sold", "bad-data",
            "recontact-later", "handed-off")
NEEDS_YES = ("email", "text", "linkedin")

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


def fill_fields(prof, seg, s, offer, start=None):
    first = (prof.get("name") or "").split()[0] if prof.get("name") else None
    vans = "van" in seg["vehicles"].lower() and "truck" not in seg["vehicles"].lower()
    suv = prof.get("segment") == "professional"
    word = "company vehicles" if suv else ("vans" if vans else "trucks")
    city = prof.get("city") or ""
    sig = None
    if s.get("name") and s.get("dealership") and s.get("address"):
        sig = "%s\n%s%s\n%s\n\nIf you'd rather not hear from me, just reply \"stop\" and I won't email again." % (
            s["name"], s["dealership"], ("\n" + s["phone"]) if s.get("phone") else "", s["address"])
    known = [x for x in (prof.get("current_vehicles"), prof.get("fleet_size") and "%s vehicles" % prof["fleet_size"],
                         prof.get("interest")) if x]
    personal = None
    fm = prof.get("fmcsa") or {}
    if prof.get("interest"):
        personal = "I noticed you were looking at the %s." % prof["interest"]
    elif fm.get("match") == "sure" and (fm.get("power_units") or 0) >= 2:
        personal = "I noticed %s runs %d trucks under its DOT number." % (
            re.sub(r",?\s+(LLC|Inc\.?|Corp\.?)$", "", prof.get("company") or "", flags=re.I), fm["power_units"])
    elif known:
        personal = "[fill: one true 'I noticed...' line about %s, e.g. from: %s]" % (prof.get("company") or "them",
                                                                           "; ".join(known))
    company = re.sub(r",?\s+(LLC|L\.L\.C\.|Inc\.?|Corp\.?|Co\.|Ltd\.?)$", "", prof.get("company") or "", flags=re.I)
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
            "vehicles": seg["vehicles"], "hook": seg["hook"], "vehicle_word": word,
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


def build_plan(prof, segments, template, s, start, offer=None):
    seg = segments.get(prof.get("segment") or "other", segments["other"])
    fields = fill_fields(prof, seg, s, offer, start)
    steps, n = [], 0
    for t in template[seg.get("sequence", "steps")]:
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
    write_json(os.path.join(p["sequences"], pid + ".json"), seq)
    prof["status"] = "archived"
    write_json(profile_path(p, pid), prof)
    write_csv(p["active"], ACTIVE_COLS, [r for r in read_csv(p["active"]) if r["id"] != pid])
    rows = [r for r in read_csv(p["archive"]) if not (r["id"] == pid and r["started"] == seq["start"])]
    rows.append({"id": pid, "name": prof.get("name"), "company": prof.get("company"), "segment": prof.get("segment"),
                 "email": prof.get("email"), "phone": prof.get("phone") or prof.get("mobile"), "started": seq["start"],
                 "ended": when, "steps_done": sum(1 for s in seq["steps"] if s["status"] == "done"),
                 "total_steps": len(seq["steps"]), "outcome": outcome, "recontact": recontact, "note": note})
    write_csv(p["archive"], ARCHIVE_COLS, rows)
    return "%s moved to the archive (%s)." % (prof.get("name") or pid, outcome)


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


def cmd_fleet_run(p, a, segments):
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
    return ids


def cmd_fleet_finish(p, a, segments):
    cfg = read_json(FLEET_SEARCH)
    folder = a.folder
    results = os.path.join(folder, "results.csv")
    if not os.path.exists(results):
        raise DeskError("No results.csv in %s yet." % folder)
    with open(results, newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    home, radius = cfg["home"], a.radius or cfg["home"]["radius_miles"]
    seen, keep, why_out = set(), [], {"duplicate": 0, "too far": 0, "closed": 0, "worked recently": 0,
                                     "do not contact": 0}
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
        if pid in busy:
            why_out["worked recently"] += 1
            continue
        if on_dnc(p, {"email": (EMAIL_RE.search(r.get("emails") or "") or [None])[0] if r.get("emails") else None,
                      "phone": r.get("phone")}):
            why_out["do not contact"] += 1
            continue
        keep.append(r)

    def seg_of(r):
        return (r.get("input_id") or "").split("|")[0] or None
    when = a.at or datetime.date.today().isoformat()
    made, merged, skipped, touched = import_rows(p, keep, "Fleet search %s" % when, segments, when, seg_of)
    print("Kept %d businesses (%d new, %d already known). Left out: %s." % (
        len(touched), made, merged, ", ".join("%d %s" % (n, k) for k, n in why_out.items() if n) or "none"))
    if not a.no_enrich:
        print("Looking each one up in USDOT carrier data...")
        enrich_many(p, touched, use_safer=not a.no_safer, quiet=True)
    labels = {k: v.get("short", v["label"]) for k, v in segments.items() if not k.startswith("_")}
    cols = ["Business", "Category", "Town", "Miles", "Phone", "Email", "Website", "DOT number", "Trucks", "Drivers",
            "Google rating", "Reviews", "Desk ID"]
    out = []
    for r, pid in zip([r for r in keep if r.get("title")], touched):
        prof = load_profile(p, pid)
        fm = prof.get("fmcsa") or {}
        try:
            dist = round(miles(home["lat"], home["lon"], float(r["latitude"]), float(r["longitude"])), 1)
        except (KeyError, TypeError, ValueError):
            dist = ""
        out.append({"Business": prof.get("company"), "Category": labels.get(prof["segment"], prof["segment"]),
                    "Town": (r.get("input_id") or "|").split("|")[-1] or prof.get("city") or "", "Miles": dist,
                    "Phone": prof.get("phone") or "", "Email": prof.get("email") or "",
                    "Website": prof.get("website") or "", "DOT number": fm.get("dot_number") or "",
                    "Trucks": fm.get("power_units") if fm.get("power_units") is not None else "",
                    "Drivers": fm.get("drivers") if fm.get("drivers") is not None else "",
                    "Google rating": r.get("review_rating") or "", "Reviews": r.get("review_count") or "",
                    "Desk ID": pid})
    out.sort(key=lambda x: (x["Category"], -(x["Trucks"] or 0) if x["Trucks"] != "" else 1, x["Miles"] or 99))
    combined = os.path.join(folder, "fleet_search.csv")
    write_csv(combined, cols, out)
    counts = {}
    for row in out:
        counts[row["Category"]] = counts.get(row["Category"], 0) + 1
    print("By category:")
    for cat, n in sorted(counts.items(), key=lambda kv: -kv[1]):
        trucks = sum(1 for row in out if row["Category"] == cat and row["Trucks"] not in ("", 0))
        print("  %-55s %4d businesses, %d with DOT-registered trucks" % (cat, n, trucks))
    print("Saved %s" % combined)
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


def enrich_profile(p, pid, use_safer=True, when=None):
    prof = load_profile(p, pid)
    company = prof.get("company")
    if not company:
        return "%s: no business name, nothing to look up" % pid
    try:
        hit = census_lookup(company, prof.get("city"))
    except Exception as e:
        return "%s: USDOT lookup failed (%s), try again later" % (pid, e.__class__.__name__)
    when = when or datetime.date.today().isoformat()
    if hit is None:
        prof["fmcsa"] = {"match": "none", "checked": when}
        write_json(profile_path(p, pid), prof)
        return "%s: no USDOT registration found (many small fleets under 10,001 lbs don't need one)" % pid
    hit["checked"] = when
    msg = ""
    if use_safer and hit["dot_number"]:
        snap, why = safer_check(hit["dot_number"])
        if snap:
            hit["safer"] = snap
            for k in ("power_units", "drivers"):
                if snap.get(k) is not None:
                    hit[k] = snap[k]
        elif why:
            msg = "; " + why
    prof["fmcsa"] = hit
    if hit["power_units"] and not prof.get("fleet_size"):
        prof["fleet_size"] = str(hit["power_units"])
    write_json(profile_path(p, pid), prof)
    return "%s: USDOT %s (%s match), %s power units, %s drivers, last updated %s%s" % (
        pid, hit["dot_number"], hit["match"], hit["power_units"], hit["drivers"], hit["last_update"] or "?", msg)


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
    steps = build_plan(prof, segments, read_json(SEQUENCE), s, start, a.offer)
    if not steps:
        raise DeskError("No steps: the profile needs at least an email or a phone number.")
    if old and old["status"] == "active":
        done = [st for st in old["steps"] if st["status"] != "pending"]
        steps = done + [st for st in steps if st["day"] > max([d["day"] for d in done] or [-1])]
        for i, st in enumerate(steps, 1):
            st["n"] = i
    seq = {"id": a.id, "start": start.isoformat(), "status": "active", "outcome": None, "ended": None,
           "segment": prof["segment"], "steps": steps, "log": []}
    write_json(seq_path, seq)
    prof["status"] = "active"
    write_json(profile_path(p, a.id), prof)
    save_active(p, prof, seq)
    print("Sequence for %s (%s), %d steps:" % (prof.get("name") or a.id, segments[prof["segment"]]["label"], len(steps)))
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


NOTION_DBS = ("page", "active", "archive", "dnc", "touches")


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
        for st in seq["steps"]:
            if st["status"] in ("done", "skipped"):
                out.append({"key": "%s#%d" % (pid, st["n"]), "desk_id": pid, "archived": seq["status"] == "archived",
                            "props": {"Touch": "%s, step %d: %s" % (pid, st["n"], st["purpose"]),
                                      "Step": st["n"], "Channel": st["channel"],
                                      "Result": st["result"] or ("skipped" if st["status"] == "skipped" else "sent"),
                                      "Subject": st["subject"] or "", "Message": (st["body"] or "")[:1900]},
                            "date": st["done_at"]})
        for i, r in enumerate(seq.get("log", []), 1):
            out.append({"key": "%s#in%d" % (pid, i), "desk_id": pid, "archived": seq["status"] == "archived",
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
        if prof.get("recent_news"):
            props["Recent news"] = prof["recent_news"]["text"][:1900]
        active.append(props)
    archive = []
    for r in read_csv(p["archive"]):
        props = {"Name": r["name"] or r["id"], "Desk ID": r["id"], "Company": r["company"], "Segment": r["segment"],
                 "Outcome": r["outcome"], "Steps done": _num(r["steps_done"]), "Total steps": _num(r["total_steps"]),
                 "Note": r["note"], "Email": r["email"] or None, "Phone": r["phone"] or None}
        for col, name in (("started", "Started"), ("ended", "Ended"), ("recontact", "Re-contact")):
            _date(props, name, r[col])
        archive.append(props)
    dnc = []
    for r in read_csv(p["dnc"]):
        props = {"Name": r["name"] or r["email"] or r["phone"], "Company": r["company"], "Email": r["email"] or None,
                 "Phone": r["phone"] or None, "What they said": r["said"]}
        _date(props, "Date", r["date"])
        dnc.append(props)
    return {"notion": s.get("notion", {}), "active": active, "archive": archive, "do_not_contact": dnc,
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
    if n in ("category", "segment", "town") and 0 < len(opts) <= 100:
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
        f.add_argument("--part", help="1/2 or 2/2: split the towns across two runs a month")
        f.add_argument("--at")
        if name == "run":
            f.add_argument("--scraper", help="path to the google-maps-scraper program")
            f.add_argument("--dry-run", action="store_true")
            f.add_argument("--no-enrich", action="store_true")
            f.add_argument("--no-safer", action="store_true")
    f = fsub.add_parser("finish")
    f.add_argument("--folder", required=True, help="the closer/fleet_search/<date> folder")
    f.add_argument("--radius", type=float)
    f.add_argument("--no-enrich", action="store_true")
    f.add_argument("--no-safer", action="store_true")
    f.add_argument("--at")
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
                                  "finish": lambda: cmd_fleet_finish(p, a, segments)}[a.fleet_cmd](), "note": lambda: cmd_note(p, a), "show": lambda: cmd_show(p, a),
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
