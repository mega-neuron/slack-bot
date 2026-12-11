# Sales Call Insights Slack Bot: Project Plan

An internal AI assistant that ingests Google Meet sales calls, analyzes them, posts a weekly
performance summary to Slack, and answers plain-English questions about calls. Each answer cites
the calls it is based on. Deals are confirmed as closed against Airtable payment records.

**Scale:** about 6 sales reps and about 100 calls per month.

---

## 1. Architecture

```
Google Workspace                     Backend (Python service)                  Slack
┌──────────────────┐   events/poll   ┌──────────────────────────────┐
│ Meet REST API    │───────────────▶ │ Ingestion worker             │
│ Drive (MP4/Docs) │                 │  → transcribe (if needed)    │
│ Calendar (guests)│                 │  → Claude analysis (JSON)    │
└──────────────────┘                 │  → store                     │
┌──────────────────┐   hourly sync   │ Airtable matcher             │   Bolt app
│ Airtable payments│───────────────▶ │ Postgres + pgvector          │◀────────────▶ @bot questions
└──────────────────┘                 │ Q&A agent (Claude + tools)   │
                                     │ Scheduler (Saturday report)  │────────────▶ #sales-weekly
                                     └──────────────────────────────┘
```

### Tech stack

| Concern | Choice |
|---|---|
| Language | Python 3.12 |
| Slack | `slack_bolt` (Socket Mode to start; Events API in production if preferred) |
| Google | `google-api-python-client` (Meet REST API v2, Drive, Calendar) |
| Airtable | `pyairtable` |
| LLM | Anthropic API (`anthropic` SDK); `claude-sonnet-5-5` for analysis and Q&A |
| Transcription fallback | Deepgram or AssemblyAI, with speaker diarization |
| Database | Postgres with `pgvector`; SQLAlchemy and Alembic for migrations |
| Scheduling | APScheduler in-process, or Cloud Scheduler hitting job endpoints |
| Hosting | Google Cloud Run with Cloud SQL (sits next to the Google data source) |

At about 100 calls a month the load is very small, so one small container is enough.

---

## 2. Data Model

| Table | Key fields |
|---|---|
| `reps` | id, name, google_email, slack_user_id, role (rep/manager), active |
| `calls` | id, meet_conference_id, calendar_event_id, rep_id, started_at, duration_sec, recording_url, transcript_source (meet/fallback), status (ingested/transcribed/analyzed/failed) |
| `call_participants` | call_id, name, email, phone, is_internal, source (calendar/meet) |
| `transcripts` | call_id, segments JSONB (speaker, start, text), full_text |
| `transcript_chunks` | call_id, chunk_text, start_ts, embedding (pgvector), used for semantic search |
| `call_analyses` | call_id, summary, prospect_name, prospect_company, prospect_email, ai_outcome, primary_objection_category, objections JSONB, not_closed_reasons, next_steps, model_version, analyzed_at |
| `payments` | airtable_record_id, email, phone, name, amount, product, paid_at (mirror of Airtable) |
| `deal_matches` | call_id, payment_id, match_method (email/phone/domain_name/name/manual), confidence, status, reviewed_by, reviewed_at |

### Two separate fields decide whether a deal is closed

- **`ai_outcome`** is what the conversation suggests. Possible values: `closed_on_call`, `verbal_commit`, `follow_up`, `lost`, `no_decision`.
- **`is_closed`** is derived from a confirmed Airtable payment match. **This is the source of truth** for the weekly report and for bot answers once Phase 3 is live.

---

## 3. Phase 1: Call Ingestion, Analysis and Weekly Report

### 3.1 Google access
- Create a GCP project and a service account with **domain-wide delegation**. It impersonates each rep to read their Meet, Drive and Calendar data.
- Scopes:
  - `https://www.googleapis.com/auth/meetings.space.readonly`
  - `https://www.googleapis.com/auth/drive.readonly`
  - `https://www.googleapis.com/auth/calendar.readonly`
- **Prerequisite:** the Workspace edition must support Meet recording and transcripts. Turn on auto-recording and transcription for the reps' sales meetings.

### 3.2 Discovering new calls
- Use the Meet REST API v2: `conferenceRecords.list` for each rep, then `conferenceRecords.recordings.list` and `conferenceRecords.transcripts.list`.
- Run a poller every 15 minutes. Later, Workspace Events API push notifications (`recording.fileGenerated`, `transcript.fileGenerated`) can replace polling.
- **Sales-call filter:** at least one attendee outside the company domain, plus an optional calendar-title keyword or calendar-label rule.
- Each conference is processed once, keyed on `meet_conference_id`.

### 3.3 Getting the transcript
1. If Meet produced a transcript, read `transcripts.entries` to get speaker names and timestamps.
2. If not, download the MP4 from Drive, extract the audio with `ffmpeg`, and send it to Deepgram or AssemblyAI with diarization.
   - Rough cost: about 75 hours a month comes to $20–30.
   - Claude does not transcribe audio itself.
3. Store the transcript as speaker segments, and also split it into chunks with embeddings for semantic search.

### 3.4 Identifying the rep and the prospect
- Link the Meet conference to its **Google Calendar event**: the event's `conferenceData.conferenceId` equals the Meet meeting code.
- **Calendar attendees give reliable emails.** Meet's own participant list often shows external guests as anonymous or with a display name only.
- **Prospect:** attendees outside the company domain.
- **Rep:** the event organizer or meeting host, looked up in the `reps` table.

### 3.5 Analysis with Claude
- Make one Claude call per transcript, with output forced into a strict JSON schema (tool use / structured output):
  - `summary`: 5–8 sentences
  - `prospect`: name, company, any email or phone mentioned
  - `ai_outcome`: one of the values in section 2
  - `objections`: list of `{category, description, quote, timestamp}`
    - Categories: `pricing`, `timing`, `authority`, `need`, `competitor`, `trust`, `other`
  - `primary_objection_category`
  - `not_closed_reasons`
  - `next_steps`
- Store `model_version` and the prompt version, so calls can be re-analyzed if the prompt changes.

### 3.6 Weekly report
- **When:** every Saturday at 09:00, company timezone.
- **Where:** a configured channel such as `#sales-weekly`, built with Block Kit.
- **Contents:**
  - Per rep: **total calls, closed deals, close rate**, and the change from the previous week
  - Team totals
  - A thread reply listing every call of the week, with date, rep, prospect, outcome and recording link
- Until Phase 3 is live, "closed" falls back to `ai_outcome = closed_on_call` and the report labels it "AI-detected".

### 3.7 Backfill
- A one-off job ingests the last 60–90 days of calls, so the report trends and Q&A have history from day one.

---

## 4. Phase 2: Slack Question Bot

### 4.1 Slack app
- Bolt app that responds to `app_mention` events and direct messages.
- It always replies in a thread.
- It also posts a "call card" for each newly analyzed call, which gives every later question in that thread its context.

### 4.2 Accuracy: tools, not memory
Claude runs as an agent with **tools backed by real SQL queries**. Numbers always come from the
database, never from the model guessing.

| Tool | Example question it answers |
|---|---|
| `resolve_rep(name)` | Maps "John" or "Sarah" to a rep ID; asks if the name is ambiguous |
| `resolve_date_range(text)` | Maps "this week" or "last month" to exact dates (company timezone) |
| `count_calls(rep?, date_from, date_to)` | "How many calls did John make this week?" |
| `deal_stats(rep?, date_from, date_to)` | "How many deals did Sarah close?" |
| `find_calls(rep?, prospect?, period?, objection_category?, closed?)` | "Show me all calls where pricing was the main objection." |
| `get_call(call_id)` | "Was this call closed?", "Summarize this call.", "What was the main objection?", "Why wasn't this deal closed?" |
| `search_transcripts(query, filters?)` | Open-ended "What did prospects say about onboarding?" (pgvector) |

### 4.3 Resolving "this call"
1. A call link or ID pasted in the message.
2. A thread started from a bot call card. Each card stores its call ID in message metadata.
3. A prospect name or date mentioned in the question, resolved with `find_calls`.
4. If it is still ambiguous, the bot replies with buttons listing the candidate calls and asks which one the user means.

### 4.4 Citations
- Every answer ends with a **Sources** block listing each call used: date, rep, prospect name, outcome and a recording link.
- The code renders sources from the tool results rather than from the model's text, so links and dates are always correct.
- Counts are quoted exactly as returned by SQL.

### 4.5 Access control (decision needed)
- **Option A:** reps see only their own calls; managers see everything.
- **Option B:** everyone sees everything.
- Either way, it is enforced in the tool layer using the asker's Slack user ID mapped to `reps.role`.

---

## 5. Phase 3: Airtable Purchase Check

### 5.1 Sync
- Pull the Airtable payments table into `payments` every hour, or on an Airtable webhook.
- Rerun matching when new payments arrive and when a new call is analyzed.

### 5.2 Matching a call to a purchaser

Matching runs in priority order and stops at the first confident match:

| # | Method | Confidence | Action |
|---|---|---|---|
| 1 | **Email exact match**: prospect email(s) from the calendar invite vs. Airtable email | High | Auto-match |
| 2 | **Phone match**: E.164-normalized phone, if captured on the invite or booking form | High | Auto-match |
| 3 | **Company domain + fuzzy name**: same email domain and name similarity ≥ 0.9 | Medium | Sent to review |
| 4 | **Name only**: name similarity ≥ 0.9, payment within the attribution window | Low | Sent to review, never auto-matched |

**Email normalization:**
- Lowercase and trim.
- Strip `+tag` suffixes.
- Ignore dots in Gmail addresses.
- Check every external attendee's email, not just the first.

**Attribution rules:**
- **Attribution window:** a payment closes a call only if `paid_at` falls within **N days after the call** (proposed N = 30).
- **Several calls with the same prospect:** credit the **most recent call before the payment**. That call's rep gets the closed deal. Earlier calls with the same prospect are marked "part of a closed deal".
- **One person with several payments:** each payment is attributed once. Repeat purchases do not create extra closed deals unless they are tied to a separate sales call.

### 5.3 Calls where no match is found

| Status | Meaning | How it is counted |
|---|---|---|
| `no_purchase_yet` | Prospect email known, no matching payment, still inside the window | **Open**. Re-checked on every sync |
| `no_purchase` | Window has passed with no payment | **Not closed** (counts against close rate) |
| `unidentified` | No prospect email could be found (e.g. joined without a calendar invite) | Counted as a call, **excluded from close rate**, flagged for review |
| `needs_review` | Medium or low-confidence candidate found | Not closed until a manager confirms |

**Review workflow:**
- `unidentified` and `needs_review` calls are posted to `#sales-bot-review`. Each post has **Confirm / Reject / Link to Airtable record** buttons.
- Confirmed links are saved with `match_method = manual` and the reviewer's name.

**Discrepancy flags (also sent to the review channel):**
- The AI says `closed_on_call`, but there is no payment after 7 days.
- A payment is matched, but the AI said `lost`.

These usually point to a matching error or a data-entry issue in Airtable.

### 5.4 Effect on the report and the bot
- Closed deals and close rate use the Airtable-based `is_closed`.
- **Close rate = closed calls ÷ calls that could be checked.**
- The report shows how many calls are still pending inside the attribution window, so recent weeks don't look artificially low.
- The bot answers "Was this call closed?" with the Airtable status and, where relevant, what the AI saw on the call.
  - Example: "Not yet. No payment found in Airtable. On the call the prospect asked for a follow-up next week."

---

## 6. Quality, Testing and Operations

- **Analysis golden set:** hand-label 15–20 real calls (outcome, main objection, close reasons) and score Claude's output against them before go-live.
- **Q&A evaluation:** about 30 questions with known answers, including every example question from the brief, run as an automated test suite.
- **Matching unit tests:** email and phone normalization, and every match, no-match and review branch.
- **Pipeline observability:** each call has a status; failed steps are retried with backoff; repeated failures post to an ops channel.
- **Privacy and security:**
  - Transcripts contain customer personal data.
  - Encrypt the database at rest.
  - Store recordings as Drive links rather than copying video.
  - Define a retention policy.
  - Keep secrets in Secret Manager.
  - Restrict the service account's impersonation to the sales reps.

---

## 7. Project Structure

```
jay-slack-bot/
  app/
    config.py              # environment settings
    db/                    # SQLAlchemy models, Alembic migrations
    google/                # meet.py, drive.py, calendar.py, auth.py
    transcription/         # deepgram.py (fallback transcription)
    analysis/              # prompts, JSON schema, analyzer.py
    airtable/              # sync.py, matcher.py, normalize.py
    slack/                 # Bolt app, handlers, Block Kit builders (report, call card, review)
    agent/                 # Q&A tools and agent loop
    jobs/                  # poll_calls, weekly_report, airtable_sync, backfill
  tests/
  evals/                   # golden calls and Q&A evaluation sets
  Dockerfile
  pyproject.toml
  .env.example
```

---

## 8. Milestones (one developer)

| Week | Deliverable |
|---|---|
| 1 | Google auth, Meet/Calendar/Drive ingestion, database schema, transcript retrieval + transcription fallback |
| 2 | Claude analysis + golden-set evaluation, backfill, Saturday weekly report → **Phase 1 complete** |
| 3 | Slack Q&A agent with tools, thread context, citations, eval suite → **Phase 2 complete** |
| 4 | Airtable sync, matcher, review-channel workflow, report and bot switched to Airtable data → **Phase 3 complete** |
| 5 | Hardening, access control, Cloud Run deployment, team rollout |

---

## 9. Open Questions

1. **Workspace edition and admin access:** are Meet recording and transcripts enabled, and can we set up domain-wide delegation?
2. **How prospects book calls:** does every prospect receive a calendar invite with their email? This is the backbone of matching. If bookings come through Calendly or a form, that is an even better email source.
3. **Airtable schema:** which fields exist (email, phone, name, payment date, product, amount)? Can one person have several payments?
4. **Definitions:**
   - Which week does the report cover (Sat–Fri or Mon–Sun)?
   - Attribution window: 30 days?
   - Close rate per call or per unique prospect?
   - Do follow-up calls with the same prospect count as separate calls?
5. **Visibility:** can reps see each other's calls, or only their own?
6. **Language:** Python as proposed, or does the team prefer TypeScript?
