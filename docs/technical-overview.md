# Technical overview

How the Sales Insights bot is built, how data moves through it, and how to run, configure and extend
it. For setup of the external accounts see [google-setup.md](google-setup.md),
[slack-setup.md](slack-setup.md) and [airtable-setup.md](airtable-setup.md).

---

## 1. Architecture

One Python 3.12 application (`app/`) with one Postgres database. It runs as a single long-lived
process (`salesbot serve`) that hosts the Slack bot and a scheduler, plus a CLI for one-off tasks.

```
                    ┌────────────────────── salesbot serve ──────────────────────┐
                    │                                                             │
 Google Meet ──────▶│ poll (15 min) ─▶ ingest ─▶ transcript ─▶ Claude analysis ──┐ │
 Calendar, Drive    │                    │            ▲                          │ │
                    │                    │      Deepgram (optional fallback)     │ │
 Transcript files ─▶│ import-call (CLI) ─┘                                       ▼ │
                    │                                                     Postgres │
 Airtable ─────────▶│ airtable sync (60 min) ─▶ payment matching ─▶ review items ▲ │
                    │                                                         │  │ │
 Slack ◀───────────▶│ Slack bot (Socket Mode): Q&A agent ─▶ Claude + DB tools ┘  │ │
                    │ call cards, review buttons, weekly report (Sat 09:00) ◀────┘ │
                    └─────────────────────────────────────────────────────────────┘
```

| Layer | Technology |
|---|---|
| Language | Python 3.12 |
| Database | PostgreSQL 16 (JSONB, GIN full-text index), SQLAlchemy 2, Alembic migrations |
| Configuration | pydantic-settings, read from `.env` |
| AI | Anthropic Claude (`claude-opus-5-5`) via the `anthropic` SDK |
| Google | Meet REST API v2, Calendar API, Drive API, service account with domain-wide delegation |
| Slack | `slack_bolt` in Socket Mode (no public URL needed), `slack_sdk` |
| Airtable | `pyairtable` |
| Scheduling | APScheduler, in-process |
| CLI | Typer (`salesbot` command) |
| Tests | pytest, in-memory SQLite, fake Google/Claude/Airtable clients |

### Code layout

| Package | Responsibility |
|---|---|
| `app/config.py` | All settings, loaded from `.env` |
| `app/db/` | SQLAlchemy models and session handling |
| `app/google/` | Meet, Calendar and Drive clients (impersonating each rep) |
| `app/transcription/` | Normalizing transcripts into speaker segments; Deepgram fallback |
| `app/pipeline/` | Sales-call rules (`classify.py`), the ingestion state machine (`ingest.py`), transcript-file import (`import_call.py`) |
| `app/analysis/` | The Claude prompt, the JSON schema of the result, and the analyzer |
| `app/deals/` | Airtable sync, normalization, payment matching, deal status, review queue |
| `app/qa/` | Question bot: database tools, agent loop, thread context, access control |
| `app/reports/` | Weekly statistics |
| `app/slack/` | Block Kit rendering, posting, the Bolt app and its button handlers |
| `app/jobs/` | Jobs run by the scheduler and the CLI (poll, report, sync, cards) |
| `app/cli.py` | The `salesbot` command |
| `migrations/` | Alembic migrations 0001–0003 |

---

## 2. Data model

| Table | Holds |
|---|---|
| `reps` | Sales team from `reps.yaml`: name, Google email, Slack user ID, role (`rep` / `manager`), active, takes_calls |
| `calls` | One row per meeting: Meet conference record (unique), rep, title, start/end, recording link, prospect phone, transcript source, **status**, status reason, attempts, Slack card location |
| `call_participants` | Attendees per call, with `is_internal` (by company domain) and source (calendar / meet / import) |
| `transcripts` | Speaker segments (JSONB) and the rendered full text; GIN full-text index for search |
| `call_analyses` | Claude's result per call: summary, prospect, outcome, evidence, objections (JSONB), main objection, not-closed reasons, next steps, model, prompt version |
| `qa_turns` | Questions and answers per Slack thread, with cited call IDs (memory for follow-ups) |
| `payments` | Mirror of the Airtable payment records, with normalized email and phone |
| `deal_matches` | Payment ↔ call links: method, confidence, status (`confirmed` / `needs_review` / `rejected`), who reviewed |
| `review_items` | Things a manager should look at, and where they were posted in Slack |

Migrations: `alembic upgrade head`. `alembic check` confirms the models and the database match.

---

## 3. Stage by stage

### 3.1 Ingestion (`app/pipeline/ingest.py`)

Every `POLL_INTERVAL_MINUTES` (15), for each active rep:

1. **List ended conferences** in the Meet API, impersonating the rep through domain-wide delegation.
   The API returns only meetings the rep *organized*, and only for 30 days.
2. **Find the calendar event** whose `conferenceData.conferenceId` equals the meeting code. Store its
   attendees, title, and a phone number found in the description (booking tools put it there).
   If another rep organized the event, the call is credited to the organizer.
3. **Decide whether it's a sales call** (`classify.py`). Skipped when there is no calendar event, no
   attendee outside `COMPANY_DOMAINS`, or the title matches none of `SALES_CALL_TITLE_KEYWORDS` (if set).
4. **Get the transcript.** Meet's own transcript is preferred. Meet can take a while to publish it, so
   the call waits (`awaiting_artifacts`) up to `TRANSCRIPT_WAIT_MINUTES` (90). After that, if a
   recording exists and `TRANSCRIPTION_PROVIDER=deepgram`, the recording is downloaded from Drive and
   transcribed by Deepgram; otherwise the call becomes `no_recording`.
5. **Analyze** with Claude (3.2). If Claude judges it not a sales conversation, the call is `skipped`.

Each call is a small state machine:

```
awaiting_artifacts ──▶ transcribed ──▶ analyzed
        │                                   
        ├──▶ skipped        (not a sales call)
        ├──▶ no_recording   (nothing to analyze)
        └──▶ failed         (error; retried up to MAX_PROCESSING_ATTEMPTS = 3, then alert to the ops channel)
```

Re-polling is safe: the conference record name is unique, and calls in a final state are left alone.

**Transcript-file import** (`import_call.py`, `salesbot import-call`) is a second entry point for calls
from other tools (or demos). It reads a header (date, rep, prospects, phone, recording link) and the
conversation, then runs the same participant rules, transcript storage and analysis. Importing the
same file twice is a no-op (the record ID is a hash of the file content).

### 3.2 Call analysis (`app/analysis/`)

- One request per call to `ANALYSIS_MODEL` with `ANALYSIS_EFFORT` (default `high`).
- **Structured output:** the request includes a JSON schema (`schema.py`), so the response is always
  valid JSON with fixed fields. It is then validated with Pydantic.
- **Input:** call metadata (title, date, duration, rep, prospect attendees with emails, other internal
  attendees) and the transcript with `[mm:ss] Speaker: text` lines.
- **Output fields:** `is_sales_call`, `summary`, `prospect_name`, `prospect_company`, `prospect_email`,
  `outcome` (`closed_on_call` | `verbal_commit` | `follow_up` | `lost` | `no_decision`),
  `outcome_evidence`, `objections` (category, description, verbatim quote, timestamp),
  `primary_objection_category` (`pricing` | `timing` | `authority` | `need` | `competitor` | `trust` |
  `other` | `none`), `not_closed_reasons`, `next_steps`.
- If the transcript didn't reveal the prospect's email, the calendar attendee's email is used.
- The model name and `PROMPT_VERSION` are stored with each analysis, so results can be traced to the
  prompt that produced them.
- Requests opt into server-side refusal fallback (`server-side-fallback-2026-07-01`), so a rare safety
  decline is retried on a fallback model instead of failing the call. Refusals and truncated output
  raise an error and mark the call `failed`.

### 3.3 Slack call cards (`app/jobs/tasks.py: post_call_cards`)

After a poll or import, every newly analyzed call from the last 3 days gets a card in
`SLACK_CALLS_CHANNEL`. The card's channel and timestamp are stored on the call, which lets the bot
know which call a thread reply is about. Older backfilled calls don't get cards, to avoid flooding.

### 3.4 Payment sync and matching (`app/deals/`)

Runs every `AIRTABLE_SYNC_INTERVAL_MINUTES` (60) and right before the weekly report.

1. **Sync** (`airtable_sync.py`): read all records from `AIRTABLE_TABLE` (optionally a view or filter
   formula), mapping the configured field names. Records are upserted into `payments`; records deleted
   in Airtable (refunds, mistakes) are removed. If the date field is empty, the record's created time
   is used.
2. **Normalize** (`normalize.py`): emails lowercased, `+tags` removed, dots ignored for Gmail; phones
   compared on their last 10 digits; names compared ignoring case, accents, punctuation and word order.
3. **Match** (`matcher.py`): each unattributed payment is compared with analyzed calls held from
   `ATTRIBUTION_WINDOW_DAYS` (30) before the payment until the end of the payment day.

   | Method | Rule | Result |
   |---|---|---|
   | `email` | Payer email = a prospect email from the invite or the call | `confirmed` |
   | `phone` | Payer phone = the phone from the invite | `confirmed` |
   | `domain_name` | Same name, and the payer's email domain = the prospect's company domain | `needs_review` |
   | `name` | Same name only | `needs_review` |

   The strongest method wins; among equals, the most recent call gets the credit. Rejected
   payment/call pairs are never proposed again.
4. **Deal status** (`status.py`), per call:

   | Status | Meaning |
   |---|---|
   | `closed` | A confirmed payment match |
   | `needs_review` | A match waits for a manager |
   | `won_on_later_call` | The prospect paid, credited to a later call |
   | `awaiting_payment` | No payment yet, still inside the window |
   | `no_purchase` | Window passed without payment |
   | `unidentified` | No prospect email or phone, so it can't be checked; left out of the close rate |

   Without Airtable configured, "closed" falls back to the AI outcome `closed_on_call`.
5. **Review queue** (`review.py`): creates items for uncertain matches, unidentified calls, calls the AI
   judged closed with no payment after `DISCREPANCY_AFTER_DAYS` (7), and paid calls the AI judged lost.
   Items resolve themselves when the situation changes. They're posted to `SLACK_REVIEW_CHANNEL` with
   buttons (Confirm / Not this call / Link a payment / Dismiss). Only reps with `role: manager` can use
   them; the message is updated in place with who decided.

### 3.5 Question bot (`app/qa/`, `app/slack/bot.py`)

Listens to `app_mention` events and direct messages over Socket Mode, and always answers in a thread.

1. **Context** (`service.py`, `context.py`): which call the thread is about (a call card thread, `#123`,
   a pasted recording link or Meet code), the last 5 questions and answers in the thread, and date
   ranges such as "this week" resolved for today in `TIMEZONE`.
2. **Agent loop** (`agent.py`): up to 10 rounds with `QA_MODEL` (`QA_EFFORT` default `medium`). Claude
   calls database tools; their results go back to it unchanged. Prompt caching is enabled.

   | Tool | Purpose |
   |---|---|
   | `call_stats` | Counts per rep: calls, closed, close rate, statuses. All "how many" questions. |
   | `find_calls` | Filtered call lists: rep, prospect, dates, outcome, closed, main or any objection, deal status |
   | `get_call` | Everything about one call, including its payments |
   | `get_transcript` | The timestamped transcript |
   | `search_transcripts` | Postgres full-text search across transcripts |
   | `list_reps` | Who's who |

3. **Grounding:** the final answer is JSON with `answer` and `source_call_ids`. Only call IDs that a
   tool actually returned in this conversation are kept, and the Sources list under the answer is
   built from the database, not from the model's text. Counts always come from SQL.
4. **Access control:** with `QA_VISIBILITY=own`, reps see only their own calls, managers see all, and
   people not in `reps.yaml` are refused. The scope is enforced inside every tool.
5. **Duplicate protection:** Slack may redeliver an event after a slow connection; the bot ignores a
   message it has already seen (channel + timestamp).

### 3.6 Weekly report (`app/reports/weekly.py`)

Every `REPORT_DAY_OF_WEEK` at `REPORT_HOUR` (Saturday 09:00) in `TIMEZONE`:

- Period: the 7 full days before the report date (Saturday to Friday), and the week before it for comparison.
- Per rep: calls, closed deals, close rate = closed ÷ (calls − unidentified), plus counts of calls
  awaiting payment and matches in review.
- Posted to `SLACK_REPORT_CHANNEL`, with a thread listing every call (number, date, rep, prospect,
  outcome, payment status, recording link).
- Airtable is synced first, so the report uses the latest payments.

---

## 4. Processes and schedule

| Command | Runs |
|---|---|
| `salesbot serve` | Slack bot + scheduler in one process (production) |
| `salesbot bot` | Slack bot only |
| `salesbot scheduler` | Scheduler only |

| Job | Interval |
|---|---|
| Poll Google Meet | every `POLL_INTERVAL_MINUTES` (15) |
| Airtable sync + matching + review items | every `AIRTABLE_SYNC_INTERVAL_MINUTES` (60), only when Airtable is configured |
| Weekly report | `REPORT_DAY_OF_WEEK` at `REPORT_HOUR` |

Jobs never overlap with themselves, and an error in one run is logged without stopping the scheduler.

### CLI for operations

| Command | Purpose |
|---|---|
| `salesbot sync-reps` | Load `reps.yaml`, look up Slack user IDs by email |
| `salesbot check-google EMAIL` | Verify Google delegation for one rep |
| `salesbot poll` / `backfill --days 30` | Ingest recent / historical calls |
| `salesbot import-call PATH…` | Import transcript files or folders |
| `salesbot status` / `retry CALL_ID` | Pipeline status counts; re-queue a failed call |
| `salesbot check-airtable` / `airtable-sync` | Check field mapping; sync and match payments |
| `salesbot review` / `resolve ID ACTION` / `link CALL_ID REF` | Review queue from the terminal |
| `salesbot ask "question"` | Ask the question bot without Slack |
| `salesbot report [--date YYYY-MM-DD] [--dry-run]` | Print or post the weekly report |

---

## 5. Configuration

All settings live in `.env` (template: `.env.example`). The main ones:

| Group | Settings |
|---|---|
| Database | `DATABASE_URL` |
| Company | `COMPANY_DOMAINS` (who is internal), `TIMEZONE`, `REPS_FILE` |
| Google | `GOOGLE_SERVICE_ACCOUNT_FILE`, `SALES_CALL_TITLE_KEYWORDS`, `POLL_LOOKBACK_HOURS`, `TRANSCRIPT_WAIT_MINUTES` |
| Transcription | `TRANSCRIPTION_PROVIDER` (`none` / `deepgram`), `DEEPGRAM_API_KEY` |
| Claude | `ANTHROPIC_API_KEY`, `ANALYSIS_MODEL`, `ANALYSIS_EFFORT`, `QA_MODEL`, `QA_EFFORT` |
| Slack | `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`, `SLACK_REPORT_CHANNEL`, `SLACK_CALLS_CHANNEL`, `SLACK_REVIEW_CHANNEL`, `SLACK_OPS_CHANNEL` |
| Access | `QA_VISIBILITY` (`all` / `own`) |
| Airtable | `AIRTABLE_TOKEN`, `AIRTABLE_BASE_ID`, `AIRTABLE_TABLE`, optional `AIRTABLE_VIEW` / `AIRTABLE_FILTER_FORMULA`, field names (`AIRTABLE_EMAIL_FIELD`, …) |
| Matching | `ATTRIBUTION_WINDOW_DAYS` (30), `DISCREPANCY_AFTER_DAYS` (7) |
| Schedule | `POLL_INTERVAL_MINUTES`, `AIRTABLE_SYNC_INTERVAL_MINUTES`, `REPORT_DAY_OF_WEEK`, `REPORT_HOUR` |

---

## 6. Deployment

- **Docker:** `docker compose --profile app up -d --build` runs `alembic upgrade head`, then
  `salesbot serve`. The compose file also provides Postgres.
- **Cloud Run (or any container host):** one service with min-instances = 1 so the scheduler and the
  Slack connection stay alive; a managed Postgres (e.g. Cloud SQL). Socket Mode means no inbound
  traffic or public URL is needed.
- **Single server / VM:** Python 3.12 + Postgres; run `salesbot serve` under a process manager
  (systemd, or a Windows service) so it restarts after reboots.
- Secrets: `.env`, `secrets/` (Google key) and `reps.yaml` are git-ignored; on a cloud host use its
  secret manager instead of files.

---

## 7. Security and data handling

- **Least privilege:** Google scopes are read-only (`meetings.space.readonly`, `calendar.readonly`,
  `drive.readonly`); the Airtable token only needs `data.records:read`.
- **Slack scopes:** `chat:write`, `users:read`, `users:read.email`, `app_mentions:read`, `im:history`,
  `im:read`, `im:write`. The bot only sees messages that mention it or are sent to it directly.
- **Data location:** transcripts, analyses and payment mirrors are stored in the company's own Postgres.
  Transcripts are sent to the Anthropic API for analysis and answers.
- **Review actions** are restricted to managers and record who decided.
- **Visibility:** `QA_VISIBILITY=own` limits reps to their own calls.

---

## 8. Testing

- `pytest`: 76 tests covering the sales-call rules, transcript handling, analysis schema, ingestion,
  file import, weekly maths, question-bot tools and access control, payment normalization and
  matching, deal statuses and the review queue. They use in-memory SQLite and fake external clients,
  ignore `.env`, and need no credentials.
- End-to-end checks against a real Postgres with simulated Google, Claude and Airtable are described
  in [../TESTING_PLAN.md](../TESTING_PLAN.md); acceptance steps are in [acceptance-tests.md](acceptance-tests.md).

---

## 9. Limits and known gaps

- **30-day window:** Google deletes Meet conference records after 30 days, so history can't be
  backfilled further; older calls would need importing from Drive or transcript files.
- **Organizer only:** a call is found through the rep who organized it in Google Calendar.
- **Meet transcripts need Business Standard or higher**, with recording and transcription turned on.
- **Single process:** the scheduler runs inside the app; run one instance only, or split polling and
  the report into scheduled jobs.
- **AI judgement** (outcome, objections) can be wrong on unusual calls; it is labelled as the AI's view,
  and payments decide what counts as closed.

---

## 10. Extending

| Change | Where |
|---|---|
| Another call source (Zoom, phone system) | Produce transcript files for `import-call`, or add a client next to `app/google/` that feeds `ingest` |
| New analysis field | `analysis/schema.py` (schema + model), `analysis/prompts.py` (bump `PROMPT_VERSION`), `db/models.py` + a migration, Slack blocks |
| New question-bot capability | A tool in `qa/tools.py` (it must respect `allowed_rep_ids`) and a line in `qa/prompts.py` |
| Different payment source (Stripe, a CRM) | Replace `deals/airtable_sync.py`; matching and statuses work on the `payments` table |
| Different report period or channel | `REPORT_DAY_OF_WEEK`, `REPORT_HOUR`, `SLACK_REPORT_CHANNEL`; layout in `slack/blocks.py` |
