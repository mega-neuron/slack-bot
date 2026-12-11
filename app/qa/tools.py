"""Database-backed tools the question bot calls. Every number in an answer comes from these, not from the model."""

import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import Select, func, literal_column, or_, select
from sqlalchemy.orm import Session, selectinload

from app.analysis.schema import ObjectionCategory, Outcome
from app.db.models import Call, CallAnalysis, CallParticipant, CallStatus, MatchStatus, Rep, Transcript
from app.deals.status import DealStatus, deal_statuses
from app.reports.weekly import compute_rep_stats, sum_stats

log = logging.getLogger(__name__)

MAX_TRANSCRIPT_CHARS = 150_000
# A literal (not a bound parameter) so queries match the expression of the ix_transcripts_fts index.
TS_CONFIG = literal_column("'english'::regconfig")


class ToolError(Exception):
    """A problem the model can fix (unknown rep, bad call ID); returned to it as an error result."""


@dataclass
class ToolContext:
    session: Session
    tz: str
    allowed_rep_ids: set[int] | None = None  # None means the asker may see every call
    seen_call_ids: set[int] = field(default_factory=set)  # calls returned by tools; only these can be cited
    statuses: dict[int, DealStatus] = field(default_factory=dict)  # deal status cache


# ---------- tool inputs ----------


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ListRepsInput(_Input):
    pass


class CallStatsInput(_Input):
    date_from: date
    date_to: date
    rep_names: list[str] | None = None


class FindCallsInput(_Input):
    rep_name: str | None = None
    prospect: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    outcome: Outcome | None = None
    closed: bool | None = None
    deal_status: DealStatus | None = None
    primary_objection: ObjectionCategory | None = None
    any_objection: ObjectionCategory | None = None
    limit: int = Field(default=20, ge=1, le=50)


class CallIdInput(_Input):
    call_id: int


class SearchTranscriptsInput(_Input):
    query: str = Field(min_length=2)
    rep_name: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    limit: int = Field(default=10, ge=1, le=20)


# ---------- helpers ----------


def _day_bounds(ctx: ToolContext, date_from: date | None, date_to: date | None) -> tuple[datetime | None, datetime | None]:
    zone = ZoneInfo(ctx.tz)
    start = datetime.combine(date_from, time.min, tzinfo=zone) if date_from else None
    end = datetime.combine(date_to + timedelta(days=1), time.min, tzinfo=zone) if date_to else None
    return start, end


def _analyzed_calls(ctx: ToolContext) -> Select:
    stmt = (
        select(Call)
        .join(CallAnalysis)
        .where(Call.status == CallStatus.ANALYZED)
        .options(
            selectinload(Call.rep),
            selectinload(Call.analysis),
            selectinload(Call.participants),
            selectinload(Call.matches),
        )
    )
    if ctx.allowed_rep_ids is not None:
        stmt = stmt.where(Call.rep_id.in_(ctx.allowed_rep_ids))
    return stmt


def _in_range(stmt: Select, ctx: ToolContext, date_from: date | None, date_to: date | None) -> Select:
    start, end = _day_bounds(ctx, date_from, date_to)
    if start:
        stmt = stmt.where(Call.started_at >= start)
    if end:
        stmt = stmt.where(Call.started_at < end)
    return stmt


def resolve_rep(ctx: ToolContext, name: str) -> Rep:
    reps = ctx.session.scalars(select(Rep)).all()
    wanted = name.strip().lower()
    for matcher in (
        lambda r: r.name.lower() == wanted,
        lambda r: r.name.lower().split()[0] == wanted,
        lambda r: wanted in r.name.lower() or wanted in r.google_email.lower(),
    ):
        matches = [r for r in reps if matcher(r)]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise ToolError(f"'{name}' matches several reps: {', '.join(r.name for r in matches)}. Ask which one.")
    raise ToolError(f"No rep named '{name}'. Known reps: {', '.join(r.name for r in reps) or 'none'}.")


def _local(ctx: ToolContext, dt: datetime) -> str:
    if dt.tzinfo is None:  # SQLite in tests drops the timezone
        dt = dt.replace(tzinfo=ZoneInfo("UTC"))
    return dt.astimezone(ZoneInfo(ctx.tz)).strftime("%Y-%m-%d %H:%M")


def _prospect(call: Call) -> str:
    analysis = call.analysis
    external = call.external_participants
    return analysis.prospect_name or (external[0].name if external and external[0].name else None) or "Unknown prospect"


def _statuses(ctx: ToolContext, calls: list[Call]) -> dict[int, DealStatus]:
    missing = [c for c in calls if c.id not in ctx.statuses]
    if missing:
        ctx.statuses.update(deal_statuses(ctx.session, missing))
    return ctx.statuses


def _call_row(ctx: ToolContext, call: Call) -> dict:
    ctx.seen_call_ids.add(call.id)
    a = call.analysis
    status = _statuses(ctx, [call])[call.id]
    return {
        "call_id": call.id,
        "date": _local(ctx, call.started_at),
        "rep": call.rep.name if call.rep else None,
        "prospect": _prospect(call),
        "company": a.prospect_company,
        "outcome": a.ai_outcome,
        "closed": status == DealStatus.CLOSED,
        "deal_status": status,
        "primary_objection": a.primary_objection_category,
        "summary": a.summary[:300],
    }


def _get_visible_call(ctx: ToolContext, call_id: int) -> Call:
    call = ctx.session.scalar(_analyzed_calls(ctx).where(Call.id == call_id))
    if call is None:
        raise ToolError(f"Call #{call_id} not found, not analyzed yet, or not visible to this user.")
    return call


# ---------- tools ----------


def list_reps(ctx: ToolContext, _: ListRepsInput) -> dict:
    stmt = select(Rep).where(Rep.active).order_by(Rep.name)
    if ctx.allowed_rep_ids is not None:
        stmt = stmt.where(Rep.id.in_(ctx.allowed_rep_ids))
    return {"reps": [{"name": r.name, "email": r.google_email, "role": r.role} for r in ctx.session.scalars(stmt)]}


def call_stats(ctx: ToolContext, args: CallStatsInput) -> dict:
    stmt = _in_range(_analyzed_calls(ctx), ctx, args.date_from, args.date_to)
    if args.rep_names:
        reps = [resolve_rep(ctx, n) for n in args.rep_names]
        stmt = stmt.where(Call.rep_id.in_([r.id for r in reps]))
        rep_names = [r.name for r in reps]
    else:
        rep_query = select(Rep.name).where(Rep.active, Rep.takes_calls)
        if ctx.allowed_rep_ids is not None:
            rep_query = rep_query.where(Rep.id.in_(ctx.allowed_rep_ids))
        rep_names = list(ctx.session.scalars(rep_query))

    calls = list(ctx.session.scalars(stmt.order_by(Call.started_at)))
    ctx.seen_call_ids.update(c.id for c in calls)
    by_rep: dict[str, list[int]] = {}
    for c in calls:
        by_rep.setdefault(c.rep.name if c.rep else "Unassigned", []).append(c.id)

    stats = compute_rep_stats(rep_names, calls, _statuses(ctx, calls))

    def row(s) -> dict:
        return {
            "calls": s.calls,
            "closed": s.closed,
            "close_rate": None if s.close_rate is None else round(s.close_rate, 3),
            "awaiting_payment": s.awaiting_payment,
            "payment_match_in_review": s.in_review,
            "unidentified_excluded_from_rate": s.unidentified,
        }

    return {
        "date_from": str(args.date_from),
        "date_to": str(args.date_to),
        "reps": [{"rep": s.rep_name, **row(s), "call_ids": by_rep.get(s.rep_name, [])} for s in stats],
        "total": row(sum_stats("Team", stats)),
    }


def find_calls(ctx: ToolContext, args: FindCallsInput) -> dict:
    stmt = _in_range(_analyzed_calls(ctx), ctx, args.date_from, args.date_to)
    if args.rep_name:
        stmt = stmt.where(Call.rep_id == resolve_rep(ctx, args.rep_name).id)
    if args.prospect:
        like = f"%{args.prospect}%"
        stmt = stmt.where(
            or_(
                CallAnalysis.prospect_name.ilike(like),
                CallAnalysis.prospect_company.ilike(like),
                CallAnalysis.prospect_email.ilike(like),
                Call.participants.any(
                    or_(CallParticipant.name.ilike(like), CallParticipant.email.ilike(like))
                    & (CallParticipant.is_internal.is_(False))
                ),
            )
        )
    if args.outcome:
        stmt = stmt.where(CallAnalysis.ai_outcome == args.outcome.value)
    if args.primary_objection:
        stmt = stmt.where(CallAnalysis.primary_objection_category == args.primary_objection.value)

    calls = list(ctx.session.scalars(stmt.order_by(Call.started_at.desc())))
    if args.any_objection:
        calls = [c for c in calls if any(o.get("category") == args.any_objection for o in c.analysis.objections)]
    if args.closed is not None or args.deal_status is not None:
        statuses = _statuses(ctx, calls)
        if args.closed is not None:
            calls = [c for c in calls if (statuses[c.id] == DealStatus.CLOSED) == args.closed]
        if args.deal_status is not None:
            calls = [c for c in calls if statuses[c.id] == args.deal_status]

    return {
        "total_matching": len(calls),
        "returned": min(len(calls), args.limit),
        "calls": [_call_row(ctx, c) for c in calls[: args.limit]],
    }


def get_call(ctx: ToolContext, args: CallIdInput) -> dict:
    call = _get_visible_call(ctx, args.call_id)
    a = call.analysis
    row = _call_row(ctx, call)
    row.update(
        {
            "title": call.title,
            "duration_minutes": round((call.duration_sec or 0) / 60),
            "prospect_email": a.prospect_email,
            "summary": a.summary,
            "outcome_evidence": a.outcome_evidence,
            "objections": a.objections,
            "not_closed_reasons": a.not_closed_reasons,
            "next_steps": a.next_steps,
            "attendees": [
                {"name": p.name, "email": p.email, "internal": p.is_internal} for p in call.participants
            ],
            "has_transcript": call.transcript_source is not None,
            "payments": [
                {
                    "airtable_record_id": m.payment.airtable_record_id,
                    "payer": m.payment.name,
                    "amount": m.payment.amount,
                    "product": m.payment.product,
                    "paid_at": _local(ctx, m.payment.paid_at),
                    "matched_by": m.method,
                    "match_status": m.status,
                }
                for m in call.matches
                if m.status != MatchStatus.REJECTED
            ],
        }
    )
    return row


def get_transcript(ctx: ToolContext, args: CallIdInput) -> dict:
    call = _get_visible_call(ctx, args.call_id)
    transcript = ctx.session.get(Transcript, call.id)
    if transcript is None:
        raise ToolError(f"Call #{call.id} has no stored transcript.")
    text = transcript.full_text
    truncated = len(text) > MAX_TRANSCRIPT_CHARS
    return {"call_id": call.id, "truncated": truncated, "transcript": text[:MAX_TRANSCRIPT_CHARS]}


def _snippet(text: str, words: list[str], width: int = 160) -> str:
    lowered = text.lower()
    positions = [p for p in (lowered.find(w) for w in words) if p >= 0]
    if not positions:
        return text[:width]
    start = max(min(positions) - width // 2, 0)
    return ("…" if start else "") + text[start : start + width] + "…"


def search_transcripts(ctx: ToolContext, args: SearchTranscriptsInput) -> dict:
    stmt = _in_range(_analyzed_calls(ctx), ctx, args.date_from, args.date_to).join(Transcript)
    if args.rep_name:
        stmt = stmt.where(Call.rep_id == resolve_rep(ctx, args.rep_name).id)

    if ctx.session.get_bind().dialect.name == "postgresql":
        query = func.websearch_to_tsquery(TS_CONFIG, args.query)
        document = func.to_tsvector(TS_CONFIG, Transcript.full_text)
        snippet = func.ts_headline(
            TS_CONFIG, Transcript.full_text, query, "MaxFragments=2, MaxWords=35, MinWords=12, StartSel=*, StopSel=*"
        )
        rows = ctx.session.execute(
            stmt.add_columns(snippet.label("snippet"))
            .where(document.op("@@")(query))
            .order_by(func.ts_rank(document, query).desc())
            .limit(args.limit)
        ).all()
        results = [(call, snip) for call, snip in rows]
    else:  # simple fallback used by tests (SQLite)
        words = [w.lower() for w in re.findall(r"\w+", args.query) if len(w) > 2]
        for word in words:
            stmt = stmt.where(Transcript.full_text.ilike(f"%{word}%"))
        calls = ctx.session.scalars(stmt.order_by(Call.started_at.desc()).limit(args.limit)).all()
        results = [(c, _snippet(c.transcript.full_text, words)) for c in calls]

    return {"matches": [{**_call_row(ctx, call), "snippet": snip} for call, snip in results]}


# ---------- registry ----------


@dataclass
class Tool:
    name: str
    description: str
    input_model: type[_Input]
    fn: Callable[[ToolContext, _Input], dict]
    schema: dict

    def definition(self) -> dict:
        return {"name": self.name, "description": self.description, "input_schema": self.schema}


def _obj(properties: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": properties, "required": required or [], "additionalProperties": False}


DATE = {"type": "string", "format": "date", "description": "YYYY-MM-DD, inclusive, company timezone"}
REP = {"type": "string", "description": "Rep's name or first name, e.g. 'John'"}
OBJECTION = {"type": "string", "enum": [c.value for c in ObjectionCategory if c != "none"]}

TOOLS: list[Tool] = [
    Tool(
        "list_reps",
        "List the sales reps and managers the bot knows about.",
        ListRepsInput,
        list_reps,
        _obj({}),
    ),
    Tool(
        "call_stats",
        "Count analyzed calls, closed deals and close rate per rep for a date range. Use this for any "
        "'how many' question. Omit rep_names for the whole team. Returns the call IDs behind each count.",
        CallStatsInput,
        call_stats,
        _obj(
            {"date_from": DATE, "date_to": DATE, "rep_names": {"type": "array", "items": REP}},
            ["date_from", "date_to"],
        ),
    ),
    Tool(
        "find_calls",
        "List analyzed calls matching filters, newest first, with outcome, primary objection and a short "
        "summary. 'total_matching' is the exact count even when fewer rows are returned.",
        FindCallsInput,
        find_calls,
        _obj(
            {
                "rep_name": REP,
                "prospect": {"type": "string", "description": "Part of the prospect's name, company or email"},
                "date_from": DATE,
                "date_to": DATE,
                "outcome": {"type": "string", "enum": [o.value for o in Outcome]},
                "closed": {"type": "boolean", "description": "true: only closed deals; false: only not closed"},
                "deal_status": {"type": "string", "enum": [d.value for d in DealStatus]},
                "primary_objection": {**OBJECTION, "description": "The main objection on the call"},
                "any_objection": {**OBJECTION, "description": "Raised at any point, not necessarily the main one"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50},
            }
        ),
    ),
    Tool(
        "get_call",
        "Full analysis of one call: summary, outcome and evidence, every objection with quotes and "
        "timestamps, why it did not close, next steps, attendees.",
        CallIdInput,
        get_call,
        _obj({"call_id": {"type": "integer"}}, ["call_id"]),
    ),
    Tool(
        "get_transcript",
        "The full timestamped transcript of one call. Use only when the analysis from get_call does not "
        "answer the question (e.g. 'what exactly did they say about X').",
        CallIdInput,
        get_transcript,
        _obj({"call_id": {"type": "integer"}}, ["call_id"]),
    ),
    Tool(
        "search_transcripts",
        "Keyword search across call transcripts. Returns matching calls with a snippet. Use for topics "
        "that are not an objection category, e.g. 'integration with Salesforce' or a competitor's name.",
        SearchTranscriptsInput,
        search_transcripts,
        _obj(
            {
                "query": {"type": "string", "description": "Words to search for"},
                "rep_name": REP,
                "date_from": DATE,
                "date_to": DATE,
                "limit": {"type": "integer", "minimum": 1, "maximum": 20},
            },
            ["query"],
        ),
    ),
]

TOOLS_BY_NAME = {t.name: t for t in TOOLS}
TOOL_DEFINITIONS = [t.definition() for t in TOOLS]


def run_tool(ctx: ToolContext, name: str, raw_input: dict) -> tuple[str, bool]:
    """Execute a tool call. Returns (result text, is_error)."""
    tool = TOOLS_BY_NAME.get(name)
    if tool is None:
        return f"Unknown tool '{name}'.", True
    try:
        args = tool.input_model.model_validate(raw_input)
        return json.dumps(tool.fn(ctx, args), default=str), False
    except ValidationError as exc:
        return f"Invalid input for {name}: {exc}", True
    except ToolError as exc:
        return str(exc), True
    except Exception:
        log.exception("Tool %s failed with input %s", name, raw_input)
        ctx.session.rollback()
        return f"{name} failed due to an internal error.", True
