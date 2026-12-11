"""Glue between Slack and the question agent: access control, thread context, history."""

from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.config import get_settings
from app.db.models import Call, CallStatus, QaTurn, Rep
from app.deals.status import deal_statuses
from app.qa.agent import Answer, answer_question
from app.qa.context import referenced_call_ids
from app.qa.tools import ToolContext

HISTORY_TURNS = 5


class AccessDenied(Exception):
    pass


def access_scope(session: Session, slack_user_id: str | None) -> set[int] | None:
    """Rep IDs whose calls this user may see; None means all calls."""
    if get_settings().qa_visibility == "all":
        return None
    rep = session.scalar(select(Rep).where(Rep.slack_user_id == slack_user_id, Rep.active)) if slack_user_id else None
    if rep is None:
        raise AccessDenied("I can only answer questions from people on the sales team list. Ask an admin to add you.")
    return None if rep.role == "manager" else {rep.id}


def _visible_calls(session: Session, ids: list[int], allowed: set[int] | None) -> list[Call]:
    if not ids:
        return []
    stmt = (
        select(Call)
        .where(Call.id.in_(ids), Call.status == CallStatus.ANALYZED)
        .options(
            selectinload(Call.rep),
            selectinload(Call.analysis),
            selectinload(Call.participants),
            selectinload(Call.matches),
        )
    )
    if allowed is not None:
        stmt = stmt.where(Call.rep_id.in_(allowed))
    calls = {c.id: c for c in session.scalars(stmt)}
    return [calls[i] for i in ids if i in calls]


def describe_call(call: Call, tz: str) -> str:
    started = call.started_at if call.started_at.tzinfo else call.started_at.replace(tzinfo=ZoneInfo("UTC"))
    prospect = (call.analysis.prospect_name if call.analysis else None) or "unknown prospect"
    company = f" ({call.analysis.prospect_company})" if call.analysis and call.analysis.prospect_company else ""
    rep = call.rep.name if call.rep else "unassigned rep"
    return f"call #{call.id} on {started.astimezone(ZoneInfo(tz)):%Y-%m-%d} — {rep} with {prospect}{company}"


def build_thread_context(
    session: Session, channel: str, thread_ts: str | None, text: str, ctx: ToolContext
) -> str:
    tz, lines = ctx.tz, []

    if thread_ts:
        card_call = session.scalar(select(Call.id).where(Call.slack_channel == channel, Call.slack_ts == thread_ts))
        for call in _visible_calls(session, [card_call] if card_call else [], ctx.allowed_rep_ids):
            lines.append(f"This thread is about {describe_call(call, tz)}.")
            ctx.seen_call_ids.add(call.id)

    mentioned = _visible_calls(session, referenced_call_ids(session, text), ctx.allowed_rep_ids)
    if mentioned:
        lines.append("The message refers to: " + "; ".join(describe_call(c, tz) for c in mentioned) + ".")
        ctx.seen_call_ids.update(c.id for c in mentioned)

    if thread_ts:
        turns = list(
            session.scalars(
                select(QaTurn)
                .where(QaTurn.channel == channel, QaTurn.thread_ts == thread_ts)
                .order_by(QaTurn.created_at.desc(), QaTurn.id.desc())
                .limit(HISTORY_TURNS)
            )
        )[::-1]
        if turns:
            lines.append("Earlier in this thread:")
            for turn in turns:
                cited = _visible_calls(session, turn.source_call_ids, ctx.allowed_rep_ids)
                ctx.seen_call_ids.update(c.id for c in cited)
                sources = f"\n  (based on: {'; '.join(describe_call(c, tz) for c in cited)})" if cited else ""
                lines.append(f"Q: {turn.question}\nA: {turn.answer}{sources}")
    return "\n".join(lines)


def handle_question(
    session: Session, channel: str, thread_ts: str | None, slack_user_id: str | None, question: str, client=None
) -> tuple[Answer, list[Call], dict]:
    """Answer a question and record it in the thread history. Returns the answer, its source calls and their deal statuses."""
    ctx = ToolContext(session=session, tz=get_settings().timezone, allowed_rep_ids=access_scope(session, slack_user_id))
    thread_context = build_thread_context(session, channel, thread_ts, question, ctx)
    answer = answer_question(ctx, question, thread_context, client=client)
    sources = _visible_calls(session, answer.source_call_ids, ctx.allowed_rep_ids)

    if thread_ts:
        session.add(
            QaTurn(
                channel=channel,
                thread_ts=thread_ts,
                slack_user_id=slack_user_id,
                question=question,
                answer=answer.text,
                source_call_ids=[c.id for c in sources],
                model=answer.model,
            )
        )
    return answer, sources, deal_statuses(session, sources)
