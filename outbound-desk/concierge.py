#!/usr/bin/env python3
"""Customer outbound (Bowtie Concierge) for service-drive customers from FOCUS and Mastermind.

Notion's Floor HQ page is the record: its Sequences database holds one row per customer, its cadence
formula sets the next-touch date, and Warm Leads holds anyone who replied. This script holds no customer
data. Claude reads the text Zack pastes, turns it into the JSON below, and this script returns what goes
into Notion: the lane, the scripts for the touch, and the properties to write.

  build  --json customer.json      new customer: check the rep, reconcile, pick a lane, draft touch 1
  next   --json row.json --done N --channel text|email|call [--date YYYY-MM-DD]
                                   touch N is done: what to write, and the drafts for touch N+1
  reply  --json row.json --how "Replied to text" [--said "..."]
                                   they replied: the Warm Leads row and the Sequences update

customer.json: {"header": {...the typed header line, split up...},
                "focus": {"first_name", "last_name", "customer_no", "salesperson", "vehicle", "vin",
                          "estimated_mileage", "last_ro", "last_ro_miles", "service_visits", "maturity",
                          "equity", "phone", "email"},
                "mastermind": {"deal_type": "lease|finance|cash", "months_remaining", "maturity", "payoff",
                               "trade_value", "equity", "mileage", "mileage_allowance", "bps",
                               "in_market", "vehicle_score", "deal_score", "vehicle", "first_name", ...},
                "consent": one of the Sequences "Consent / source" options}
Never put Focus's plain "Mileage" (the one under "Mileage at Sale") in estimated_mileage: it isn't the odometer.
"""
import argparse
import datetime
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, "concierge.json")
MAKES = r"(chevrolet|chevy|gmc|ford|ram|dodge|toyota|honda|nissan|jeep|hyundai|kia|subaru|mazda|volkswagen|vw|" \
        r"bmw|mercedes-benz|mercedes|audi|lexus|acura|infiniti|buick|cadillac|lincoln|chrysler|tesla|volvo)"
BANNED = re.compile(r"\$|\bprices?\b|\bpricing\b|\bpayments?\b|\bmonthly\b|\bper month\b|\bapr\b|\brates?\b|"
                    r"\bdiscounts?\b|\brebates?\b|\bpayoff\b|\bmsrp\b|cash back|below invoice|\bdown payment|"
                    r"due at signing|act now|limited time|last chance|don't miss out|\bhurry\b|\bguaranteed\b|"
                    r"best deal|lowest|\u2014|just checking in|just following up|"
                    r"(even )?if you (don['\u2019]?t|do not|didn['\u2019]?t|never) (buy|purchase)|buy(ing)? from us", re.I)
CHANNEL_NAME = {"text": "Text", "email": "Email", "call": "Phone/Voicemail"}


class ConciergeError(Exception):
    pass


def config():
    with open(CONFIG, encoding="utf-8") as fh:
        return json.load(fh)


def num(v):
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    m = re.search(r"-?\(?[\d,]+(\.\d+)?\)?", str(v))
    if not m:
        return None
    text = m.group(0)
    neg = text.startswith("(") or str(v).strip().startswith("-")
    val = float(text.strip("()-").replace(",", ""))
    return -val if neg else val


def day(v):
    if not v:
        return None
    if isinstance(v, datetime.date):
        return v
    s = str(v).strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y", "%b %Y", "%B %Y", "%m/%Y"):
        try:
            return datetime.datetime.strptime(s[:10] if fmt == "%Y-%m-%d" else s, fmt).date()
        except ValueError:
            pass
    return None


def model_of(vehicle):
    """'2024 Chevrolet Silverado 1500 4WD Crew Cab LT' -> 'Silverado'."""
    words = re.sub(r"^\s*(19|20)\d\d\s+", "", vehicle or "").strip()
    words = re.sub(r"^%s\s+" % MAKES, "", words, flags=re.I).split()
    return words[0].rstrip(",") if words else "vehicle"


def plural(word):
    return word + ("es" if re.search(r"(s|x|z|ch|sh)$", word, re.I) else "s")


def months_between(a, b):
    return (b.year - a.year) * 12 + (b.month - a.month) + (0 if b.day >= a.day else -1)


# ---------- reconcile FOCUS and Mastermind ----------
def reconcile(data, today):
    f, m, h = data.get("focus") or {}, data.get("mastermind") or {}, data.get("header") or {}
    flags = []
    has_focus = any(v not in (None, "") and str(v).strip().upper() != "NOT VISIBLE" for v in f.values())
    hold = None  # any customer the user enters is theirs to sell (the Focus rep has usually left)
    eqs = [x for x in (num(f.get("equity")), num(m.get("equity"))) if x is not None]
    if not eqs and num(m.get("trade_value")) is not None and num(m.get("payoff")) is not None:
        eqs = [num(m["trade_value"]) - num(m["payoff"])]
    equity = max(eqs) if eqs else None
    if len(eqs) == 2 and eqs[0] != eqs[1]:
        flags.append("Equity differs (Focus %s, Mastermind %s); used the higher." % tuple(
            "{:,.0f}".format(x) for x in eqs))
    miles = [x for x in (num(f.get("estimated_mileage")), num(m.get("mileage"))) if x is not None]
    mileage = max(miles) if miles else None
    maturity = day(f.get("maturity")) or day(m.get("maturity"))
    if day(f.get("maturity")) and day(m.get("maturity")) and day(f["maturity"]) != day(m["maturity"]):
        flags.append("Maturity differs (Focus %s, Mastermind %s); used Focus." % (f["maturity"], m["maturity"]))
    months = months_between(today, maturity) if maturity else num(m.get("months_remaining"))
    deal = (m.get("deal_type") or h.get("deal_type") or "").lower()
    if not deal and str(h.get("lease", "")).strip().upper().startswith("Y"):
        deal = "lease"
    deal = "lease" if "lease" in deal else "finance" if ("financ" in deal or "loan" in deal or "retail" in deal) \
        else "cash" if ("cash" in deal or "paid" in deal) else ""
    vehicle = f.get("vehicle") or m.get("vehicle") or h.get("vehicle") or ""
    first = (f.get("first_name") or m.get("first_name") or h.get("first_name") or "").strip().title() or None
    last = (f.get("last_name") or m.get("last_name") or h.get("name") or "").strip().title() or None
    if not has_focus:
        flags.append("No Focus profile: running on Mastermind alone.")
    missing = ["%s %s" % (src, k) for src, part in (("Focus", f), ("Mastermind", m)) for k, v in part.items()
               if str(v).strip().upper() == "NOT VISIBLE"]
    if missing:
        flags.append("NOT VISIBLE, re-copy: " + ", ".join(missing))
    said = str(m.get("warranty") or f.get("warranty") or "").lower()
    year = re.match(r"\s*((?:19|20)\d\d)\b", vehicle or "")
    # only claim it where the data shows it: the paste says expired, or the car is 5+ model years old with 60k+ miles
    warranty_out = ("expired" in said or "out of" in said or "not in effect" in said) or bool(
        year and today.year - int(year.group(1)) >= 5 and mileage is not None and mileage >= 60000)
    allow = num(m.get("mileage_allowance"))
    if allow and mileage and mileage > allow:
        flags.append("Over the lease mileage allowance ({:,.0f} vs {:,.0f}).".format(mileage, allow))
    return {"hold": hold, "flags": flags, "first": first, "last": last, "vehicle": vehicle,
            "model": model_of(vehicle), "vin": f.get("vin") or h.get("vin"), "equity": equity, "mileage": mileage,
            "maturity": maturity.isoformat() if maturity else None, "months_left": months, "deal": deal,
            "last_ro": f.get("last_ro"), "service_visits": num(f.get("service_visits")),
            "phone": f.get("phone") or m.get("phone"), "email": f.get("email") or m.get("email"),
            "scores": {k: m.get(k) for k in ("bps", "in_market", "vehicle_score", "deal_score") if m.get(k)},
            "customer_no": f.get("customer_no") or h.get("customer_no"), "notes": h.get("notes"),
            "warranty_out": warranty_out,
            "consent": data.get("consent") or ("EBR (RO date)" if f.get("last_ro") else "Service only")}


def pick_lane(rec, today):
    if rec["hold"]:
        return None, rec["hold"]
    deal, eq, months = rec["deal"], rec["equity"], rec["months_left"]
    if deal == "lease" and months is not None and months <= 6:
        return "1", None
    if deal == "lease":
        return ("2" if eq is not None and eq >= 0 else "3"), None
    if deal == "finance":
        return ("4" if eq is not None and eq >= 0 else "5"), None
    if deal == "cash":
        return "6", None
    ro = day(rec.get("last_ro"))
    if (ro and (today - ro).days <= 548) or rec.get("service_visits"):
        return "7", None
    return "8", None


# ---------- drafting ----------
def when_text(maturity, today):
    d = day(maturity)
    if not d:
        return "soon"
    months = months_between(today, d)
    if months <= 0:
        return "this month" if d.month == today.month else "very soon"
    if months == 1:
        return "next month"
    return "in %s" % d.strftime("%B")


def fields(rec, today):
    cfg = config()
    model = rec["model"]
    p95 = cfg["p95"].replace("{models}", plural(model))
    good = rec["equity"] is not None and rec["equity"] >= 0
    out_ = rec.get("warranty_out")
    return {"first": rec["first"] or "[fill: first name]", "model": model, "models": plural(model),
            "owned_lead": ("%s's factory warranty is no longer in effect based on its age" % model) if out_
            else "%s is paid off" % model,
            "owned_subject": ("your %s and its warranty" % model) if out_ else ("your %s, owned outright" % model),
            "when": when_text(rec["maturity"], today), "p95": p95,
            "p95_and": (", and " + p95) if good else "",
            "miles_clause": (", and it's at {:,.0f} miles now".format(rec["mileage"])) if rec["mileage"] else "",
            "miles_milestone": (" is at {:,.0f} miles".format(rec["mileage"])) if rec["mileage"]
            else " has been with you a while"}


def fill(text, f):
    out = re.sub(r"\{(\w+)\}", lambda mm: str(f.get(mm.group(1), "[fill: %s]" % mm.group(1))), text)
    return out[0].upper() + out[1:] if out else out


def check(scripts):
    problems = []
    for name, text in scripts.items():
        for hit in sorted({m.group(0) for m in BANNED.finditer(text)}):
            problems.append("%s script has %r" % (name, hit))
    sentences = [s for s in re.split(r"(?<=[.?!])\s+", scripts["text"].replace(" " + config()["me"]["stop_line"], ""))
                 if s.strip()]
    if len(sentences) > 3:
        problems.append("text script is %d sentences (3 max)" % len(sentences))
    if not scripts["text"].startswith("Hey "):
        problems.append('text script must open with "Hey [Name],"')
    return problems


def channels(rec):
    """Which channels the consent on file allows."""
    c = (rec.get("consent") or "").lower()
    ok = {"email"}
    if "dnc" not in c:
        ok.add("call")
    if "signed" in c or "written" in c:
        ok.add("text")
    return ok


def touches(lane):
    return len(config()["lanes"][lane]["touches"])


def draft(rec, lane, touch, today):
    cfg = config()
    me = cfg["me"]
    ln = cfg["lanes"][lane]
    t = ln["touches"][min(touch, len(ln["touches"])) - 1]
    f = fields(rec, today)
    hook, ask = fill(t["hook"], f), fill(t["ask"], f)
    # every marketing text carries the STOP line (NJ: required on the first one; always is simplest and safe)
    text = "Hey %s, it's %s. %s %s %s" % (f["first"], me["self_id"], hook, ask, me["stop_line"])
    sig = me["signature"] + "".join("\n" + x for x in (me.get("phone"), me.get("address")) if x)
    if not me.get("address"):
        sig += "\n[fill: dealership street address (required in marketing email)]"
    email = "Subject: %s\n\nHey %s,\n\n%s %s\n\n%s\n\n%s\n\nIf you'd rather not hear from me, reply \"stop\" and I won't email again." % (
        fill(ln["subject"], f), f["first"], "It's %s." % me["self_id"], hook, ask, sig)
    ok = channels(rec)
    phone = me.get("phone") or "[fill: your cell]"
    follow = "text" if "text" in ok else "email"
    call = 'Opener: "Hey %s, it\'s %s. %s %s"\nIf they\'re interested: ask them to send a few photos and the vehicle info ' \
           'in the app so you can give them an accurate appraisal. Ask for a time only after they say yes, with two ' \
           'choices (like Thursday at 4:30 or Saturday at 10).\n' \
           'Voicemail (about 20 seconds, live only): "Hey %s, it\'s %s. %s No need to call back, I\'ll shoot you a ' \
           'quick %s. If you\'d rather talk, I\'m at %s, again, %s."' % (
               f["first"], me["self_id"], hook, ask, f["first"], me["self_id"], hook, follow, phone, phone)
    scripts = {"text": text, "email": email, "call": call}
    problems = check(scripts)
    if problems:
        raise ConciergeError("Draft broke a wording rule, nothing written: " + "; ".join(problems))
    want = t["channel"]
    use = want if want in ok else ("call" if "call" in ok and want == "text" else "email")
    return scripts, use, ok


def next_steps(rec, lane, use, ok, touch):
    cfg = config()
    when = {"call": cfg["calls"], "text": cfg["texts"], "email": "any time"}[use]
    steps = ["Touch %d of %d: %s script (%s). Never outside 8am to 9pm their time." % (
        touch, touches(lane), use, when)]
    if "text" not in ok:
        steps.append("No written text consent on file, so no marketing texts (NJ). Use the email or call script.")
    if "call" not in ok:
        steps.append("On Do Not Call: email only.")
    steps.append('Tell Claude "touch %d done by %s" and the next touch gets drafted and dated.' % (touch, use))
    steps.append("If they reply: tell Claude, and they move to Warm Leads. Then have them send photos and the "
                 "vehicle info in the app for an accurate appraisal (Mastermind values are estimates).")
    return steps


def notes_line(rec, lane_why):
    bits = []
    if rec.get("customer_no"):
        bits.append("Customer #%s" % rec["customer_no"])
    if rec.get("vin"):
        bits.append("VIN %s" % rec["vin"])
    if rec["deal"]:
        bits.append(rec["deal"])
    if rec["maturity"]:
        bits.append("maturity %s" % rec["maturity"])
    if rec["mileage"]:
        bits.append("{:,.0f} mi (higher of Focus est. and Mastermind)".format(rec["mileage"]))
    if rec.get("last_ro"):
        bits.append("last RO %s" % rec["last_ro"])
    for k, v in rec["scores"].items():
        bits.append("%s %s" % (k.replace("_", " "), v))
    text = "Lane why: %s. " % lane_why + "; ".join(bits) + "."
    if rec["flags"]:
        text += " CHECK: " + " ".join(rec["flags"])
    if rec.get("notes"):
        text += " Your notes: %s" % rec["notes"]
    return text


def cmd_build(data, today):
    rec = reconcile(data, today)
    lane, why_hold = pick_lane(rec, today)
    name = " ".join(x for x in (rec["first"], rec["last"]) if x) or "[fill: name]"
    if lane is None:
        return {"status": "HOLD", "customer": name, "why": why_hold, "flags": rec["flags"]}
    cfg = config()
    scripts, use, ok = draft(rec, lane, 1, today)
    props = {"Customer": name, "Lane": cfg["lanes"][lane]["name"], "Status": "Not started", "Touch #": 0,
             "Current vehicle": rec["vehicle"] + (", ~{:,.0f} mi".format(rec["mileage"]) if rec["mileage"] else ""),
             "Consent / source": rec["consent"], "Text script": scripts["text"], "Email script": scripts["email"],
             "Call script": scripts["call"], "Notes": notes_line(rec, cfg["lanes"][lane]["why"])}
    if rec["equity"] is not None:
        props["Est. equity ($)"] = round(rec["equity"])
    if rec["maturity"]:
        props["date:Lease/Loan end:start"] = rec["maturity"]
        props["date:Lease/Loan end:is_datetime"] = 0
    if rec["phone"]:
        props["Phone"] = rec["phone"]
    if rec["email"]:
        props["Email"] = rec["email"]
    return {"status": "OK", "customer": name, "lane": lane, "lane_name": cfg["lanes"][lane]["name"],
            "why": cfg["lanes"][lane]["why"], "flags": rec["flags"], "touch": 1, "channel": use,
            "scripts": scripts, "notion": props,
            "next_steps": ["Check the three numbers that decide the lane against your screens: maturity date, "
                           "equity (and its sign), and miles vs. allowance."] + next_steps(rec, lane, use, ok, 1)}


def lane_from_name(name):
    for k, v in config()["lanes"].items():
        if v["name"].lower() == (name or "").lower() or k == str(name):
            return k
    raise ConciergeError("Unknown lane %r" % name)


def row_record(row):
    """A Sequences row (as Claude reads it from Notion) back into what the drafts need."""
    vehicle = re.sub(r",?\s*~?[\d,]+\s*mi\b.*$", "", row.get("Current vehicle") or "")
    miles = re.search(r"([\d,]+)\s*mi\b", row.get("Current vehicle") or "")
    full = (row.get("Customer") or "").strip()
    first = full.split(",")[1].strip().split()[0] if "," in full else (full.split() or [None])[0]
    return {"first": first, "model": model_of(vehicle), "vehicle": vehicle, "equity": num(row.get("Est. equity ($)")),
            "mileage": num(miles.group(1)) if miles else None, "maturity": row.get("Lease/Loan end"),
            "consent": row.get("Consent / source")}


def cmd_next(row, done, channel, when, today):
    if channel not in CHANNEL_NAME:
        raise ConciergeError("channel must be text, email or call")
    lane = lane_from_name(row.get("Lane"))
    rec = row_record(row)
    props = {"Touch #": done, "Channel used": CHANNEL_NAME[channel], "date:Date contacted:start": when.isoformat(),
             "date:Date contacted:is_datetime": 0, "date:Next date override:start": None}
    if done >= touches(lane):
        props["Status"] = "No response"
        return {"customer": row.get("Customer"), "finished": True, "notion": props,
                "note": "That was the last touch. Status is now No response: monthly nurture (the formula brings "
                        "them back in 90 days). Their next service visit restarts the lane."}
    props["Status"] = "In sequence"
    scripts, use, ok = draft(rec, lane, done + 1, today)
    props.update({"Text script": scripts["text"], "Email script": scripts["email"], "Call script": scripts["call"]})
    return {"customer": row.get("Customer"), "touch": done + 1, "channel": use, "scripts": scripts,
            "next_steps": next_steps(rec, lane, use, ok, done + 1), "notion": props}


def cmd_reply(row, how, said, today):
    seq = {"Status": "Moved to Warm Leads"}
    if said:
        seq["Last response"] = said[:1900]
    warm = {"Customer": row.get("Customer"), "How engaged": how, "Stage": "New reply",
            "Next action": "Have them send photos and the vehicle info in the app for an accurate appraisal, "
                           "then set a time.", "date:Next action date:start": today.isoformat(),
            "Notes": said or ""}
    if (said or "").strip().lower() in ("stop", "stop.", "unsubscribe") or re.search(r"\bstop\b", said or "", re.I):
        return {"customer": row.get("Customer"), "opted_out": True,
                "notion_sequences": {"Status": "Opted out", "Last response": said},
                "note": "STOP means out of ALL marketing. Status set to Opted out; no Warm Leads row."}
    return {"customer": row.get("Customer"), "notion_sequences": seq, "notion_warm_leads": warm,
            "note": "Create the Warm Leads row with Source sequence pointing at their Sequences row."}


def show(out):
    if out.get("status") == "HOLD":
        print("HOLD: %s\n  %s" % (out["customer"], out["why"]))
    else:
        if out.get("lane"):
            print("%s -> Lane %s, %s: %s" % (out["customer"], out["lane"], out["lane_name"], out["why"]))
        for fl in out.get("flags") or []:
            print("CHECK: " + fl)
        if out.get("note"):
            print(out["note"])
        if out.get("scripts"):
            print("\nTouch %d, send by %s" % (out["touch"], out["channel"]))
            for k in ("text", "email", "call"):
                print("\n--- %s ---\n%s" % (k.upper(), out["scripts"][k]))
        if out.get("next_steps"):
            print("\nNext steps:")
            for i, s in enumerate(out["next_steps"], 1):
                print("  %d. %s" % (i, s))
    print("\nJSON:\n" + json.dumps(out, indent=1, ensure_ascii=False))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--today", help="YYYY-MM-DD (tests)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--json", required=True, help="file, or - for stdin")
    n = sub.add_parser("next")
    n.add_argument("--json", required=True)
    n.add_argument("--done", type=int, required=True, help="the touch number just completed")
    n.add_argument("--channel", required=True, choices=sorted(CHANNEL_NAME))
    n.add_argument("--date")
    r = sub.add_parser("reply")
    r.add_argument("--json", required=True)
    r.add_argument("--how", required=True, help='a Warm Leads "How engaged" option, e.g. "Replied to text"')
    r.add_argument("--said", default="")
    a = ap.parse_args(argv)
    today = day(a.today) if a.today else datetime.date.today()
    raw = sys.stdin.read() if a.json == "-" else open(a.json, encoding="utf-8").read()
    data = json.loads(raw)
    try:
        if a.cmd == "build":
            out = cmd_build(data, today)
        elif a.cmd == "next":
            out = cmd_next(data, a.done, a.channel, day(a.date) if a.date else today, today)
        else:
            out = cmd_reply(data, a.how, a.said, today)
    except ConciergeError as e:
        print("ERROR: %s" % e, file=sys.stderr)
        return 1
    show(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
