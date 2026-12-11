# Testing Plan: Sales Call Insights Bot

## 1. Purpose

Confirm that the bot meets every requirement in the project brief before the sales team relies on
it. Every number it reports and every answer it gives must be correct and traceable to real calls.

This plan covers **what** is tested, **how**, **where**, **by whom**, and **when testing is
finished**. The step-by-step procedures are in [docs/acceptance-tests.md](docs/acceptance-tests.md).

---

## 2. Scope

### In scope
| Phase | Requirement from the brief |
|---|---|
| 1 | Pull in each Google Meet call; transcribe it if no transcript exists; analyze and store it |
| 1 | Track each rep's calls over time |
| 1 | Every Saturday, post per-rep **total calls, closed deals, close rate** to Slack |
| 2 | Answer plain-English questions in Slack (the 7 example questions and similar ones) |
| 2 | Answers are accurate, based on analyzed data, and cite the calls (recording link, date, rep, prospect) |
| 3 | Check Airtable payments to mark deals closed; feed the report and the question bot |
| 3 | Match calls to people in Airtable as documented; handle calls with no match |

### Out of scope
- Calls older than 30 days (the Google Meet API deletes conference records after 30 days)
- Load and performance testing (about 100 calls a month is far below any limit)
- Penetration testing; Google, Slack and Airtable security are relied on
- Transcription accuracy of Google Meet itself

---

## 3. Test levels

| Level | What it proves | How | Who | Status |
|---|---|---|---|---|
| **L1: Unit tests** | Each rule and calculation is correct: sales-call filter, transcript handling, report maths, question-bot tools, access control, payment matching, deal status, review actions | `pytest` (69 tests); in-memory database with simulated Google, Claude and Airtable | Developer | ✅ Passing |
| **L2: Local integration** | Components work together on a real Postgres: migrations, ingestion pipeline, report, full-text search, Airtable sync, matching, review queue, CLI commands | End-to-end scripts on a local Postgres with simulated external services | Developer | ✅ Passing (24 + 12 checks) |
| **L3: Live integration** | Real Google Meet, Calendar, Drive, Claude, Slack and Airtable connections work | Setup checks: `check-google`, `check-airtable`, first `poll`, `report`, the bot answering in Slack | Developer + admin | ☐ Needs credentials |
| **L4: Acceptance (UAT)** | The bot meets the brief from a user's point of view, with known test calls | [docs/acceptance-tests.md](docs/acceptance-tests.md), sections 0–5 | Sales manager + developer | ☐ Not started |
| **L5: Pilot** | It works on real sales calls during a normal week | Run in production for 1–2 weeks with the real team | Sales manager | ☐ Not started |

---

## 4. Test environments

| Environment | Used for | Components |
|---|---|---|
| **Developer machine** | L1, L2 | Python 3.12, local Postgres (Docker, or the temporary pgserver), simulated external services |
| **Test** | L3, L4 | Real Google Workspace (2 test reps), real Slack workspace with **test channels**, a **copy** of the Airtable payments table, a Claude API key |
| **Production** | L5 | Real reps, real channels, the real Airtable table |

**Test channels to create:** `#salesbot-test-report`, `#salesbot-test-calls`, `#salesbot-test-review`, `#salesbot-test-ops`.
Use a separate database for the test environment, or reset it before the pilot.

---

## 5. Test data

### 5.1 Role-play calls (L4)
Eight 5-minute calls with **known outcomes**, so every result can be checked against the truth:

| ID | Rep | Scenario | Checks |
|---|---|---|---|
| T1 | A | Prospect buys on the call | Closed detection; email match to Airtable |
| T2 | A | Lost on price; mentions "HubSpot integration" | Pricing objection; keyword search |
| T3 | B | "Revisit next quarter" | Timing objection; follow-up outcome |
| T4 | B | Wants it, but the CFO must approve | Verbal commit; closed via Airtable despite the AI outcome |
| T5 | A | Lost: competitor is cheaper | Second pricing call; name-only match review |
| T6 | B | Prospect joins without a calendar invite | Unidentified call; excluded from close rate; manual link |
| T7 | A | Internal meeting | Skipped as not a sales call |
| T8 | B | Recorded with transcription off | Fallback transcription or `no_recording` |

### 5.2 Airtable test payments (L4)
| Record | Purpose |
|---|---|
| P1 | T1's email in a different case: automatic match |
| P2 | T4's email with a `+tag`: normalization |
| P3 | Same company as T3, matching name: review (reject it) |
| P4 | Matching name only, for T5: review (confirm it) |
| P5 | Unknown person: no matching call |
| P6 | Payment for T6: linked by hand |

### 5.3 Data protection
Use colleagues or volunteers as prospects, never real customers, in L3 and L4. Delete the test
payments after testing.

---

## 6. Approach per requirement

| # | Requirement | How it is verified | Detailed steps |
|---|---|---|---|
| R1 | Meet calls pulled in | Every test call appears once; internal meeting skipped; re-poll creates no duplicates | §1.1 |
| R2 | Transcription fallback | T8 gets a Deepgram transcript, or is marked `no_recording` with a reason | §1.2 |
| R3 | Analysis stored | AI outcome and objection compared with the known scenario of each call | §1.3 |
| R4 | Calls tracked per rep | Per-rep counts by question and in the report match the test data | §1.4 |
| R5 | Saturday report | Numbers checked by hand; posts to Slack; fires automatically on schedule | §1.5 |
| R6 | Plain-English questions | All 7 brief questions asked in Slack; answers compared with the expected answers | §2.1 |
| R7 | Accurate and grounded | No invented calls, numbers or quotes; follow-ups, unknown names and unanswerable questions handled | §2.1, §2.2 |
| R8 | Answers cite calls | Every answer lists its source calls with a working recording link, date, rep and prospect | §2.1 |
| R9 | Airtable connected | Field mapping check; payments synced | §3.1, §3.2 |
| R10 | Payment marks closed | Report and bot switch to payment-based closed deals; close rate checked by hand | §3.3 |
| R11 | Matching explained | Matching document reviewed by the sales manager | §3.4 |
| R12 | No-match handling | Review queue, manual link, unidentified calls, "AI closed but no payment", window expiry | §3.5 |

Section numbers refer to [docs/acceptance-tests.md](docs/acceptance-tests.md).

---

## 7. Schedule

| Step | Activity | Duration | Depends on |
|---|---|---|---|
| 1 | Set up Google, Slack, Airtable test table, Claude key ([README](README.md) and `docs/`) | ½–1 day | Admin access |
| 2 | L3 live integration checks | 1 hour | Step 1 |
| 3 | Record the 8 test calls | 1–2 hours | Step 2; 2 reps + volunteers |
| 4 | Phase 1 acceptance (§1) | 1 hour | Transcripts ready |
| 5 | Phase 2 acceptance (§2) | 1 hour | Step 4 |
| 6 | Phase 3 acceptance (§3) | 1–2 hours | Step 5; test payments added |
| 7 | Robustness checks (§5) | 30 min | Step 6 |
| 8 | Fix defects and retest | 1–3 days | Findings |
| 9 | Pilot with the real team (L5) | 1–2 weeks | Sign-off of steps 4–7 |

---

## 8. Entry and exit criteria

### Entry (start acceptance testing when)
- L1 and L2 pass
- All accounts and keys are configured, and `check-google` / `check-airtable` succeed
- Test channels exist, with the bot invited

### Exit (acceptance is complete when)
- Every row in the sign-off table (§10) passes
- No open **critical** or **high** defects
- **Question bot:** all 7 brief questions answered correctly with correct sources; zero invented facts across all L4 questions
- **Report:** numbers equal the hand count for every rep, with and without Airtable
- **AI analysis:** correct outcome on at least 7 of 8 test calls, and correct main objection on all of T2–T5. A miss is logged as a prompt-tuning item, not a blocker, unless it repeats in the pilot.

### Pilot exit (go live when)
- Two consecutive Saturday reports posted on time and confirmed correct by the sales manager
- The review queue was worked through and stayed manageable (target: fewer than 10 items a week)
- No wrong answers reported by the team, or all reported ones fixed

---

## 9. Defect handling

| Severity | Definition | Example | Rule |
|---|---|---|---|
| **Critical** | Wrong numbers or invented facts reach users, or a core flow is broken | Report counts a call twice; bot cites a call that doesn't exist | Fix before sign-off |
| **High** | A requirement doesn't work in a common case | Payment with an exact email isn't matched | Fix before sign-off |
| **Medium** | Works, but with a workaround or in edge cases only | Review message doesn't refresh after a button press | Fix before the pilot ends |
| **Low** | Wording, formatting, cosmetic | Date format in the call list | Backlog |
| **Tuning** | The AI misjudged a call's outcome or objection | Verbal commit labelled closed | Collect examples; adjust the analysis prompt |

Log each defect with the test ID (e.g. §2.1 Q4), the call ID (`#id`), what was expected, what
happened, and a screenshot or command output. `salesbot status` and the `status_reason` column
usually explain pipeline issues.

---

## 10. Sign-off

| Requirement | Level | Tester | Date | Pass? |
|---|---|---|---|---|
| R1 Meet calls pulled in | L4 | | | ☐ |
| R2 Transcription fallback | L4 | | | ☐ |
| R3 Analysis stored | L4 | | | ☐ |
| R4 Calls tracked per rep | L4 | | | ☐ |
| R5 Saturday report | L4 | | | ☐ |
| R6 Plain-English questions | L4 | | | ☐ |
| R7 Accurate and grounded | L4 | | | ☐ |
| R8 Answers cite calls | L4 | | | ☐ |
| R9 Airtable connected | L4 | | | ☐ |
| R10 Payment marks closed | L4 | | | ☐ |
| R11 Matching explained | L4 | | | ☐ |
| R12 No-match handling | L4 | | | ☐ |
| Pilot completed | L5 | | | ☐ |

**Approved for production by:** ____________________  **Date:** __________
