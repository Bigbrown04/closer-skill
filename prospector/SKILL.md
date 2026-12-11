---
name: prospector
description: >-
  Prospector. Finds new leads and performs the cold outreach. Builds a list of local businesses
  from public listings, checks each one's own website for the gap you fix (no online booking, not
  mobile-friendly, slow, no Google Ads tag, no reviews, no online ordering), ranks them with the
  reason, puts the best on the board, and writes a short, specific, honest opening email for each
  one with the legal footer and an opt-out. Every email waits for your yes. Use when the user says
  "find me leads", "find customers", "prospect", "cold email", "cold outreach", "build a lead list",
  "who should I reach out to", or "get me new clients".
argument-hint: "[find <who> in <where> | draft <contact>]"
---

# prospector

The Prospector fills the top of the board with **fleet buyers**: local trade and service businesses
that run work trucks and vans (landscapers, contractors, plumbers, HVAC, electricians, tree services,
cleaners, movers). It finds them, ranks them by how likely they are to need trucks soon, and writes
the first email. It never sends anything itself.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/leads.py" audit https://greenacreslandscaping.example --type Landscaper
python3 "${CLAUDE_SKILL_DIR}/leads.py" rank --csv closer/leads.csv --offer "Silverado and Express fleet pricing with upfits"
python3 "${CLAUDE_SKILL_DIR}/leads.py" add --top 10 --value 45000
python3 "${CLAUDE_SKILL_DIR}/leads.py" draft --contact mike-green-acres
python3 "${CLAUDE_SKILL_DIR}/leads.py" record --contact mike-green-acres --text-file /tmp/opening.txt \
    --subject "Your trucks at Green Acres Landscaping" --approval "yes" --at 2026-12-14T09:02
```

## Steps

1. **Who.** Ask what kind of business and where ("landscapers and plumbers in Freehold, NJ"), and
   confirm the user's offer (for example "Silverado and Express fleet pricing with upfits") and the
   dealership's postal address are in `closer/pipeline.json` (`/pipeline init`).
2. **Find.** Search public listings (Google Maps results, a Google Maps scraper CSV, the local chamber
   of commerce, a trade directory). For each business: name, owner or manager if the business's own
   site names them, type, the email published on its own site (or none), website, phone. Write
   `closer/leads.csv` with the columns `name, who, type, email, website, city, phone`. Never guess
   personal emails, never scrape behind a login, never buy a list.
3. **Score.** `leads.py rank --csv closer/leads.csv`. It reads one public page per site, slowly, and
   ranks by **fleet signals**:

   | Signal | Points | What it means |
   | --- | --- | --- |
   | trade | 3 | The business type is a trade that runs work trucks |
   | trucks | 3 | The site mentions trucks, vans, trailers or a fleet |
   | hiring | 3 | The site says they're hiring (more crew, more trucks) |
   | crews | 2 | The site mentions crews, technicians or installers |
   | service-area | 2 | They cover a wide area (lots of miles on vehicles) |
   | commercial | 1 | They do commercial work |
   | established | 1 | "Since 1998", "family owned", years in business |
   | no-site | 1 | No website found, so call them instead |

   A signal is a hint, not proof. Never claim to know how many trucks they own or what they drive.
4. **Pick.** Show the ranked list with each reason. The user chooses who goes on the board;
   `leads.py add --top N` adds them as leads. Anyone on the suppression list is skipped.
5. **Write.** For each lead, `leads.py draft --contact <id>`. Read the site yourself and make the first
   line more specific if you can, with something true (a photo of their trucks, a town they serve).
   Keep it under 90 words. Fill every `[fill: ...]`. Never quote a price or a discount the user has
   not given you: the sales manager sets fleet pricing.
6. **Ask.** Show one email. "Send this to Mike Russo at Green Acres Landscaping? Reply yes or no."
   One email per question, every time, even when there are 47 of them.
7. **Send.** On a yes, create it as a Gmail draft from the user's account, and the user presses Send
   (or, if the user asked for it, send it through the Gmail connector right after that yes).
   For leads with only a phone number, give the user a 3-line call opener instead.
8. **Log.** Only after it went out: `leads.py record --approval "<their yes, word for word>"`. The deal
   moves to `contacted` and `/follow-up` takes over. At most 50 openings a day: it protects the
   dealership's email reputation and keeps this one-to-one, not bulk mail.

## Example

"Trade businesses in Freehold, Howell and Marlboro, NJ": the top results shown with reasons
(Green Acres Landscaping: trade that runs work trucks, hiring now; Shore Line Plumbing & Heating: site
mentions vans and technicians...). The opening to Mike Russo, subject "Your trucks at Green Acres
Landscaping": "I saw on your site that Green Acres runs its own trucks. I handle commercial and fleet
accounts at a local Chevy dealer..." The list is `leads.example.csv` (illustrative: every business in
it is fictional).

## What it never does

- Never sends, and never records an email that did not go out.
- Never emails anyone on the suppression list or marked do-not-contact.
- Never invents a fact about the business, a mutual friend, a past conversation or a fake "Re:".
- Never hides who is writing or makes opting out hard.

## Consent and truth

- Nothing is sent, booked or signed without the user's explicit yes for that exact message, invite or
  document. Claude drafts, the user says "yes", then it goes out from the user's own accounts.
  One yes per message. Never "yes to all".
- Every cold email is honest and legal: a real subject line, the sender's real name and business, a postal
  address, and a plain way to opt out (CAN-SPAM in the US; in the UK, EU and Canada cold email to people
  needs a lawful basis or consent first, so check before emailing there). Opt-outs are honoured forever.
- Public business information only: the company's own site and public listings, never a person's private
  life, home or family, and nothing behind a login.
- Never invent a number, a result, a client, a review or a deadline.
