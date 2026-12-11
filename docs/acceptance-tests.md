# Acceptance tests

Step-by-step checks that the bot meets each requirement in the original brief. Work through the
sections in order: each phase builds on the data created by the one before. Tick the sign-off
table at the end as you go.

Plan for **half a day** once accounts are set up. Most of that time is recording the test calls and
waiting for Meet to produce transcripts.

---

## 0. Before you start

### 0.1 Accounts and config
- [ ] Google set up per [google-setup.md](google-setup.md); `salesbot check-google <rep email>` succeeds for **two reps**
- [ ] Slack set up per [slack-setup.md](slack-setup.md), with the bot invited to the report, calls and review channels
- [ ] Airtable set up per [airtable-setup.md](airtable-setup.md), pointing at a **test table** (a copy of your payments table) so you can add fake payments safely
- [ ] `ANTHROPIC_API_KEY` set
- [ ] `reps.yaml` lists the two test reps (`role: rep`) and yourself (`role: manager`); `salesbot sync-reps` run
- [ ] Database migrated: `alembic upgrade head`

### 0.2 Automated tests (baseline)
```powershell
.venv\Scripts\python -m pytest
```
**Expected:** all tests pass (69 at time of writing).

### 0.3 Handy database queries
Run with `docker compose exec db psql -U salesbot -c "<query>"`:
```sql
-- Q1: pipeline status of every call
select id, status, status_reason, transcript_source, title, started_at from calls order by id;
-- Q2: what the AI concluded
select call_id, ai_outcome, primary_objection_category, prospect_name, prospect_email, left(summary, 100)
from call_analyses order by call_id;
-- Q3: payment matches
select m.call_id, p.airtable_record_id, p.email, m.method, m.status from deal_matches m join payments p on p.id = m.payment_id;
```

---

## 1. Test data: record these calls

Use two reps (**Rep A**, **Rep B**) and colleagues or friends playing prospects with **personal
email addresses** (not your company domain). Each call needs about 5 minutes of role-play. For
every call except T6 and T7, the rep creates a **Calendar event with Google Meet**, invites the
prospect's email, and turns on **recording and transcription**.

| ID | Rep | Prospect plays… | Must clearly say on the call | Expected AI outcome / main objection |
|---|---|---|---|---|
| T1 | A | Buys on the call | "Great, I'll pay today." | closed_on_call / none |
| T2 | A | Declines on price | "That's way over our budget." | lost / pricing |
| T3 | B | Interested, but not now | "Let's revisit next quarter." | follow_up / timing |
| T4 | B | Needs boss approval | "I like it, but my CFO has to approve." | verbal_commit / authority |
| T5 | A | Declines, says a competitor is cheaper | "Competitor X is half the price." | lost / pricing |
| T6 | B | Joins **by link only, no calendar invite**. To get past the sales filter, invite one external colleague to the event, but have a different person join by link and play the prospect. | anything | analyzed; later "Prospect not identifiable" (no invite email) — see note in §4.5 |
| T7 | A | **Internal meeting**, two colleagues only | anything | skipped (not a sales call) |
| T8 | B | Recorded, but **transcription turned off** | anything | fallback transcript, or `no_recording` |

> Write down each prospect's email; you'll use them in Airtable later.
> Mention a product name or topic (e.g. "HubSpot integration") on T2 so you can test search.

---

## 2. Phase 1: ingestion, analysis, weekly report

### 1.1 Calls are pulled in from Google Meet
1. Wait until Meet has emailed the transcripts (5–20 minutes after each call).
2. Run `salesbot poll --since-hours 24`, then `salesbot status`.

**Expected:**
- [ ] T1–T6 and T8 appear in **Q1**; none is duplicated.
- [ ] T7 has status `skipped` with reason "no external attendees".
- [ ] T1–T5 have status `analyzed` and `transcript_source = meet`.
- [ ] Each analyzed call has the right rep and a working **recording link**. Open one.
- [ ] Running `salesbot poll` again changes nothing (no duplicates, no new analysis).

### 1.2 Transcribed when no transcript exists (T8)
- **With `TRANSCRIPTION_PROVIDER=deepgram`** and a key set: after `TRANSCRIPT_WAIT_MINUTES` (90 by default; set it to 5 for this test), poll again.
  - [ ] T8 becomes `analyzed` with `transcript_source = deepgram`.
- **Without the fallback:**
  - [ ] T8 becomes `no_recording` with the reason "no Meet transcript and fallback transcription is disabled".

### 1.3 Calls are analyzed and stored correctly
Run **Q2** and compare it with the table in section 1.

- [ ] Outcomes match the expected AI outcome for T1–T5.
- [ ] The main objection is right for T2, T3, T4 and T5.
- [ ] The prospect name and email are filled in, taken from the calendar invite.
- [ ] Spot-check one summary against the recording; it should be accurate, not invented.

> If an outcome is wrong, note the call ID. Misjudged calls are prompt-tuning input, not code bugs.

### 1.4 Each rep's calls are tracked over time
- [ ] `salesbot ask "How many calls did each rep have this week?"` counts Rep A as 3 (T1, T2, T5) and Rep B as 2–4 (T3, T4, plus T6/T8 if analyzed).
- [ ] The weekly report's "Changes in brackets are vs. the previous week" values are correct (see 1.5).

### 1.5 Weekly report: calls, closed deals and close rate per rep
1. `salesbot report --dry-run --date <the Saturday after your test calls>`

   **Expected:**
   - [ ] Covers the Saturday–Friday before that date.
   - [ ] **Per rep:** total calls, closed deals, close rate. Check the numbers by hand.
     - Without Airtable: closed = calls the AI judged `closed_on_call`, so Rep A has 1 of 3 = 33%.
   - [ ] The thread lists every call with its number `#id`, date, rep, prospect, outcome and recording link.
2. `salesbot report --date <same date>` posts it to `SLACK_REPORT_CHANNEL`.
   - [ ] The message and its thread appear in Slack; the links open the recordings.
3. **Automatic Saturday posting.** Temporarily set `REPORT_DAY_OF_WEEK` to today and `REPORT_HOUR` to the next hour, then run `salesbot serve`.
   - [ ] The report posts by itself at that hour.
   - [ ] Afterwards, restore `REPORT_DAY_OF_WEEK=sat` and `REPORT_HOUR=9`.

---

## 3. Phase 2: Slack question bot

Run `salesbot serve` (or `salesbot bot`). Ask each question in Slack by **@mentioning the bot** in a
channel, or by DM. For every answer, check:

- **(a)** the answer is correct against your test data
- **(b)** a **Sources** list follows, showing each call's number, date, rep, prospect, outcome and a working **recording link**
- **(c)** nothing is invented: no calls, quotes or numbers that don't exist

### 2.1 The questions from the brief
| # | Ask | Expected answer |
|---|---|---|
| Q1 | "How many calls did *Rep A* make this week?" | 3 (T1, T2, T5), with those three calls as sources |
| Q2 | "How many deals did *Rep B* close?" | 0 without Airtable (T4 is only a verbal commit); after Phase 3, whatever Airtable says |
| Q3 | In **T1's card thread** (`SLACK_CALLS_CHANNEL`): "Was this call closed?" | Yes, with a quote such as "I'll pay today" |
| Q4 | "What was the customer's main objection on call #*T2's id*?" | Pricing, quoting "over our budget" with a timestamp |
| Q5 | "Why wasn't #*T3's id* closed?" | Timing: wants to revisit next quarter |
| Q6 | "Show me all calls where pricing was the main objection." | T2 and T5 |
| Q7 | "Summarize this call." (in T4's card thread, or paste T4's recording link) | An accurate summary that mentions CFO approval |

- [ ] Q1–Q7 all meet (a), (b) and (c).

### 2.2 Context and follow-ups
- [ ] In the thread from Q4, ask "And what should the rep do next?" **without** naming the call. The bot answers about T2.
- [ ] Paste a recording link: "Summarize <link>". The bot picks the right call.
- [ ] Ask "Which calls mentioned HubSpot integration?" The bot returns T2 (keyword search).
- [ ] Ask "How many calls did Zed make?" The bot says there's no such rep and lists the real reps.
- [ ] If two reps share a first name, ask about that name. The bot asks which one you mean.
- [ ] Ask an unanswerable question, e.g. "What's the prospect's budget for 2028?" The bot says the data doesn't show it and doesn't guess.

### 2.3 Visibility (only if you'll use `QA_VISIBILITY=own`)
Set `QA_VISIBILITY=own` and restart.
- [ ] Rep A asks about a Rep B call: told it's not found or not visible.
- [ ] Rep A asks "How many calls did the team make?": only Rep A's calls are counted.
- [ ] A manager sees everything.
- [ ] Someone not in `reps.yaml` is politely refused.

---

## 4. Phase 3: Airtable purchase check

### 3.1 Connection and field mapping
- [ ] `salesbot check-airtable` lists your fields, and the email, name, amount and date shown match the records.

### 3.2 Add test payments to the **test** Airtable table
| Record | Email | Name | Date | Tests |
|---|---|---|---|---|
| P1 | T1 prospect's **exact** email, in UPPERCASE | T1 prospect | 1 day after T1 | Email match, case-insensitive |
| P2 | T4 prospect's email, with a `+test` tag (e.g. `jane+test@gmail.com`) | T4 prospect | 2 days after T4 | Email normalization |
| P3 | A **different** email at the same company as T3's prospect (skip if T3 used Gmail) | T3 prospect's exact name | after T3 | Company + name → review |
| P4 | A **different** personal email | T5 prospect's exact name | after T5 | Name only → review |
| P5 | `nobody-xyz@example.com` | Nobody | today | No matching call |

Then run `salesbot airtable-sync`.

**Expected output and data:**
- [ ] `matched_confirmed: 2` (P1, P2) and `matched_needs_review: 2` (P3, P4; 1 if you skipped P3)
- [ ] `payments_without_call: 1` (P5)
- [ ] **Q3** shows P1 → T1 and P2 → T4 by `email` as `confirmed`, and P3/P4 as `needs_review`.
- [ ] Running `salesbot airtable-sync` a second time adds no new matches or review items.

### 3.3 Closed deals in the report and the bot now come from Airtable
- [ ] `salesbot report --dry-run --date <same Saturday>`:
  - Closed now counts T1 and T4 (P1, P2), even though the AI called T4 only a "verbal commit".
  - The note reads "Closed = payment found in Airtable within 30 days…".
  - Call lines show "Paid", "No payment yet", "Payment match in review", etc.
- [ ] Check the close rate by hand: closed ÷ (calls − calls that couldn't be checked).
- [ ] Ask "How many deals did *Rep B* close?" Now 1 (T4), with T4 as the source and its payment mentioned.
- [ ] Ask "Was #*T2's id* closed?" No; no payment found, and it's still within the window if recent.

### 3.4 Matching explanation
- [ ] [airtable-setup.md](airtable-setup.md) explains how calls are matched (email, phone, company + name, name) and what happens when nothing matches. Share it with the team.

### 3.5 Calls where no match is found
1. **Review queue in Slack.** With `SLACK_REVIEW_CHANNEL` set, the sync posts items.
   - [ ] P3/P4: "Possible payment match" with **Confirm / Not this call**.
     - Press **Confirm** on P4 (your user must be the manager in `reps.yaml`). The message updates; T5 is now closed.
     - Press **Not this call** on P3. T3 is not closed, and the next sync doesn't propose that pairing again.
   - [ ] A non-manager presses a button and gets a private "Only managers…" message; nothing changes.
2. **Call that can't be checked (T6).**
   - [ ] T6 shows as "Prospect not identifiable", is **left out of the close rate**, and is counted in the report note.
   - [ ] It appears in the review channel with **Link a payment**. Add a payment P6 for T6's prospect, sync, press **Link a payment**, and enter P6's record ID (`rec…`).
     - T6 becomes closed and the message shows "Payment … linked by @you".
   - [ ] Enter a nonsense value in the form: an inline error appears and nothing changes.

   > Note: T6 is only flagged if *no* external attendee email is on the invite. If the bot recognizes
   > the colleague you invited, T6 will show as "No payment yet" instead. That's correct too, since
   > a checkable email exists.
3. **"AI said closed, but no payment."** Set `DISCREPANCY_AFTER_DAYS=0` temporarily. Delete P1 from Airtable, then sync.
   - [ ] P1's mirror is removed, and T1 now appears as "AI says this call closed, but no payment was found".
   - [ ] Re-add P1 and sync: the item auto-resolves and the Slack message updates.
4. **Attribution window.** Set `ATTRIBUTION_WINDOW_DAYS=1` temporarily and sync.
   - [ ] Unpaid test calls older than 1 day show "No purchase" instead of "No payment yet".
   - [ ] Restore `30` and `7` afterwards.
5. **Terminal equivalents.**
   - [ ] `salesbot review` lists open items.
   - [ ] `salesbot link <call id> <email or rec…>` attributes a payment.
   - [ ] `salesbot resolve <item id> dismiss` closes an item.

---

## 5. Robustness and operations

- [ ] **Restart safety:** stop `salesbot serve` mid-poll and start it again. No duplicate calls or analyses.
- [ ] **Failure alert:** temporarily set a wrong `ANTHROPIC_API_KEY` and record a short call. It shows `failed` in `salesbot status`, and a warning appears in `SLACK_OPS_CHANNEL`. Restore the key, then run `salesbot retry <id>` and `salesbot poll`; it becomes `analyzed`.
- [ ] **Secrets:** `.env`, `secrets/` and `reps.yaml` are not committed (`git status` doesn't list them).
- [ ] **Cleanup:** delete the test payments from the test Airtable table, or point `AIRTABLE_TABLE` at the real table.

---

## Sign-off

| Requirement (from the brief) | Tests | Pass? |
|---|---|---|
| Connect to Google Meet recordings; pull in each call | 1.1 | ☐ |
| Transcribe if no transcript is available | 1.2 | ☐ |
| Analyze and store each call | 1.3 | ☐ |
| Track each rep's calls over time | 1.4, 1.5 | ☐ |
| Every Saturday: per-rep total calls, closed deals, close rate in Slack | 1.5 | ☐ |
| Ask questions in plain English from Slack (all 7 examples) | 2.1 | ☐ |
| Answers accurate and based on analyzed data | 2.1 (a)(c), 2.2 | ☐ |
| Answers reference the calls (recording link, date, rep, prospect) | 2.1 (b) | ☐ |
| Connect to Airtable payment records | 3.1 | ☐ |
| Purchase marks the deal closed; feeds the report and the bot | 3.2, 3.3 | ☐ |
| Explain how calls are matched to Airtable | 3.4 | ☐ |
| Handle calls with no match | 3.5 | ☐ |
