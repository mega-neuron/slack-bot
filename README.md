# Sales Call Insights Bot

Ingests Google Meet sales calls, analyzes them with Claude, and posts a weekly per-rep report to
Slack, and answers plain-English questions about calls in Slack. See [PLAN.md](PLAN.md) for the full
three-phase plan. **All three phases are implemented.**

## How it works (Phase 1)

```
every 15 min                                                           Saturday 09:00
  for each rep ─▶ Meet conferences (ended) ─▶ Calendar event ─▶ sales call?      │
                                               (attendee emails)  │ no → skipped  ▼
                                                                  ▼ yes     weekly report
                  Meet transcript ──(missing)──▶ Deepgram fallback          per rep: calls,
                         │                                                  closed, close rate
                         ▼                                                  ─▶ Slack channel
                  Claude analysis (summary, outcome, objections, next steps)  + thread with
                         │                                                    every call
                         ▼
                      Postgres
```

Each call moves through these statuses:
- `awaiting_artifacts`: Meet is still generating the transcript.
- `analyzed`: done.
- `skipped`: not a sales call. Either there is no calendar event, no external attendee, the title doesn't match the keyword filter, or Claude judged it not a sales conversation.
- `no_recording`: nothing to analyze.
- `failed`: retried up to `MAX_PROCESSING_ATTEMPTS` times, then posted to the ops channel.

"Closed" in Phase 1 means Claude judged the deal **closed on the call**. Phase 3 replaces this
with Airtable payment matching (`is_closed()` in [app/reports/weekly.py](app/reports/weekly.py)).

## How the question bot works (Phase 2)

People @mention the bot or DM it. It replies in a thread:

1. **Context.** [app/qa/service.py](app/qa/service.py) works out which call the thread is about: a call card thread, `#123`, a pasted recording link or a Meet code. It also adds the last few questions and answers from the thread and the date ranges ("this week", "last month") for today.
2. **Agent loop.** [app/qa/agent.py](app/qa/agent.py): Claude calls database tools from [app/qa/tools.py](app/qa/tools.py):

| Tool | Used for |
|---|---|
| `call_stats` | Any "how many" question: calls, closed deals, close rate per rep |
| `find_calls` | Lists filtered by rep, prospect, dates, outcome, closed, main or any objection |
| `get_call` | Everything about one call: summary, outcome evidence, objections with quotes, why not closed |
| `get_transcript` | The exact wording, when the analysis isn't enough |
| `search_transcripts` | Topics that aren't an objection category (Postgres full-text search) |
| `list_reps` | Who's who |

3. **Accuracy and citations.**
   - Counts come from SQL, never from the model.
   - The final answer is structured JSON with `source_call_ids`.
   - Only IDs that the tools actually returned in this conversation (and that the asker may see) are kept. The **Sources** list (date, rep, prospect, outcome, recording link) is built from the database, not from the model's text.
4. **Access.** `QA_VISIBILITY=own` limits reps to their own calls, enforced inside every tool.

You can test without Slack: `salesbot ask "How many calls did John make this week?"`

## How deals are confirmed (Phase 3)

With Airtable connected, a deal is **closed only when a payment is matched to the call**:
1. **Exact email or phone:** matched automatically.
2. **Same company and name, or name only:** a manager confirms it.
3. **Credit:** the most recent call within 30 days before the payment gets the deal.

Calls with no prospect email or phone can't be checked, so they're left out of the close rate and
flagged for review. The rules, every status, and the review workflow are explained in
[docs/airtable-setup.md](docs/airtable-setup.md). Without Airtable, "closed" falls back to the AI's
judgement of the call.

## Setup

Prerequisites: Python 3.12 and Docker Desktop (for local Postgres).

```bash
py -3.12 -m venv .venv
.venv\Scripts\activate          # Windows; use: source .venv/bin/activate on macOS/Linux
pip install -e ".[dev]"

docker compose up -d db         # Postgres on localhost:5432
cp .env.example .env            # then fill it in
cp reps.example.yaml reps.yaml  # then fill it in
alembic upgrade head
salesbot sync-reps
```

Credentials and accounts:
- Google: [docs/google-setup.md](docs/google-setup.md)
- Slack: [docs/slack-setup.md](docs/slack-setup.md)
- Airtable: [docs/airtable-setup.md](docs/airtable-setup.md)
- Claude: `ANTHROPIC_API_KEY` from <https://console.anthropic.com/>
- Optional: `DEEPGRAM_API_KEY` for calls that have a recording but no Meet transcript

## Commands

| Command | What it does |
|---|---|
| `salesbot check-google EMAIL` | Verify Google delegation for one rep |
| `salesbot sync-reps` | Load `reps.yaml` into the database and look up Slack user IDs |
| `salesbot poll` | Ingest and analyze recently ended calls once |
| `salesbot backfill --days 30` | Ingest history (the Meet API keeps only 30 days) |
| `salesbot status` | Status counts and recent failures |
| `salesbot retry CALL_ID` | Re-queue a failed call |
| `salesbot report --dry-run` | Print the weekly report; drop `--dry-run` to post to Slack |
| `salesbot check-airtable` | Show how Airtable records map to payment fields |
| `salesbot airtable-sync` | Sync payments, match them to calls, update the review queue |
| `salesbot review` | List items waiting for a manager |
| `salesbot resolve ID confirm\|reject\|dismiss` | Resolve a review item |
| `salesbot link CALL_ID rec…\|email` | Attribute a payment to a call by hand |
| `salesbot ask "question"` | Ask the question bot from the terminal |
| `salesbot bot` | Run only the Slack question bot |
| `salesbot serve` | Run everything: question bot + polling + Saturday report |
| `salesbot scheduler` | Run only polling + Saturday report |

**First run, step by step:**
1. `check-google` for one rep.
2. `backfill --days 30`.
3. `status`.
4. `report --dry-run`.
5. Read a few analyses in the database and compare them with what really happened on those calls.

## Running in production

`docker compose --profile app up -d --build` runs migrations, then `salesbot serve` (bot + scheduler). For Cloud Run,
deploy the same image as a service with min-instances = 1 so the scheduler stays alive. Later you can
split polling and the report into Cloud Run Jobs triggered by Cloud Scheduler.

## Configuration notes
- `ANALYSIS_MODEL` defaults to `claude-opus-5-5`. At about 100 calls a month the analysis cost is small.
- Requests opt into server-side refusal fallback, so a rare safety-classifier decline is retried on a fallback model instead of failing the call.
- `SALES_CALL_TITLE_KEYWORDS`: leave empty to treat every meeting with an external attendee as a sales call.
- `TRANSCRIPT_WAIT_MINUTES` (default 90): how long to wait for Meet's transcript before using the fallback or marking the call `no_recording`.

## Tests
```
pytest
```
The tests use in-memory SQLite and fake Google and Claude clients, so they need no credentials.

## Layout
```
app/
  config.py           settings from .env
  db/                 SQLAlchemy models + session
  google/             Meet, Calendar, Drive clients (domain-wide delegation)
  transcription/      transcript segments + Deepgram fallback
  analysis/           Claude prompt, JSON schema, analyzer
  pipeline/           sales-call rules + ingestion state machine
  reports/            weekly stats
  deals/              Airtable sync, payment matching, deal status, review queue
  qa/                 question bot: tools, agent loop, thread context, access
  slack/              Block Kit rendering, posting, Bolt app
  jobs/               poll / report / sync-reps tasks, scheduler
  cli.py              `salesbot` command
migrations/           Alembic
tests/
docs/                 Google, Slack and Airtable setup guides
```
