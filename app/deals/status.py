"""Whether each call became a deal. Airtable payments are the source of truth when connected."""

from datetime import UTC, datetime, timedelta
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.analysis.schema import Outcome
from app.config import get_settings
from app.db.models import Call, DealMatch, MatchStatus
from app.deals.matcher import aware, call_identity


class DealStatus(StrEnum):
    CLOSED = "closed"  # payment matched to this call (or AI-detected close when Airtable is off)
    NEEDS_REVIEW = "needs_review"  # an uncertain payment match is waiting for a manager
    WON_ON_LATER_CALL = "won_on_later_call"  # the prospect paid, credited to a later call
    AWAITING_PAYMENT = "awaiting_payment"  # no payment yet, still inside the attribution window
    NO_PURCHASE = "no_purchase"  # window passed with no payment
    UNIDENTIFIED = "unidentified"  # no prospect email or phone, so payments can't be checked
    NOT_CLOSED = "not_closed"  # AI-only mode: the AI did not judge the call closed


DEAL_STATUS_LABELS = {
    DealStatus.CLOSED: "Paid",
    DealStatus.NEEDS_REVIEW: "Payment match in review",
    DealStatus.WON_ON_LATER_CALL: "Paid after a later call",
    DealStatus.AWAITING_PAYMENT: "No payment yet",
    DealStatus.NO_PURCHASE: "No purchase",
    DealStatus.UNIDENTIFIED: "Prospect not identifiable",
    DealStatus.NOT_CLOSED: "Not closed",
}


def is_closed(call: Call) -> bool:
    if get_settings().airtable_enabled:
        return any(m.status == MatchStatus.CONFIRMED for m in call.matches)
    return call.analysis is not None and call.analysis.ai_outcome == Outcome.CLOSED_ON_CALL


def deal_statuses(session: Session, calls: list[Call], now: datetime | None = None) -> dict[int, DealStatus]:
    """Deal status for each call, keyed by call ID."""
    if not get_settings().airtable_enabled:
        return {c.id: DealStatus.CLOSED if is_closed(c) else DealStatus.NOT_CLOSED for c in calls}

    now = now or datetime.now(UTC)
    window = timedelta(days=get_settings().attribution_window_days)
    statuses: dict[int, DealStatus] = {}
    undecided = []
    for call in calls:
        match_statuses = {m.status for m in call.matches}
        if MatchStatus.CONFIRMED in match_statuses:
            statuses[call.id] = DealStatus.CLOSED
        elif MatchStatus.NEEDS_REVIEW in match_statuses:
            statuses[call.id] = DealStatus.NEEDS_REVIEW
        else:
            undecided.append(call)

    later_wins = _won_calls_after(session, min((aware(c.started_at) for c in undecided), default=now))
    for call in undecided:
        identity = call_identity(call)
        started = aware(call.started_at)
        if not identity.checkable:
            statuses[call.id] = DealStatus.UNIDENTIFIED
        elif any(
            won_start > started and (identity.emails & won.emails or identity.phones & won.phones)
            for won_start, won in later_wins
        ):
            statuses[call.id] = DealStatus.WON_ON_LATER_CALL
        elif now < started + window:
            statuses[call.id] = DealStatus.AWAITING_PAYMENT
        else:
            statuses[call.id] = DealStatus.NO_PURCHASE
    return statuses


def _won_calls_after(session: Session, since: datetime):
    won = session.scalars(
        select(Call)
        .join(DealMatch)
        .where(DealMatch.status == MatchStatus.CONFIRMED, Call.started_at > since)
        .options(selectinload(Call.participants), selectinload(Call.analysis))
    ).unique()
    return [(aware(c.started_at), call_identity(c)) for c in won]
