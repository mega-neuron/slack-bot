"""Review queue for managers: uncertain matches, unidentifiable prospects, and AI/payment disagreements."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.analysis.schema import Outcome
from app.config import get_settings
from app.db.models import Call, CallStatus, DealMatch, MatchStatus, Payment, Rep, ReviewItem, ReviewKind
from app.deals.matcher import SAME_DAY_GRACE, aware
from app.deals.normalize import normalize_email
from app.deals.status import DealStatus, deal_statuses


class ReviewError(Exception):
    """A review action that can't be applied; the message is shown to the user."""


def can_review(session: Session, slack_user_id: str | None) -> bool:
    """Managers review. If no managers are configured, anyone may."""
    managers = set(session.scalars(select(Rep.slack_user_id).where(Rep.role == "manager", Rep.active)))
    managers.discard(None)
    return not managers or slack_user_id in managers


def _open_item(session: Session, kind: str, call_id: int, match_id: int | None) -> ReviewItem | None:
    stmt = select(ReviewItem).where(ReviewItem.kind == kind, ReviewItem.call_id == call_id)
    stmt = stmt.where(ReviewItem.match_id.is_(None) if match_id is None else ReviewItem.match_id == match_id)
    return session.scalar(stmt)


def refresh_review_items(session: Session, now: datetime | None = None) -> tuple[list[ReviewItem], list[ReviewItem]]:
    """Create review items for new problems and auto-resolve ones that no longer apply.

    Returns (new items, auto-resolved items).
    """
    settings = get_settings()
    now = now or datetime.now(UTC)
    window = timedelta(days=settings.attribution_window_days)
    discrepancy_age = timedelta(days=settings.discrepancy_after_days)

    calls = session.scalars(
        select(Call)
        .where(Call.status == CallStatus.ANALYZED, Call.started_at >= now - window * 2)
        .options(selectinload(Call.participants), selectinload(Call.analysis), selectinload(Call.matches))
    ).all()
    statuses = deal_statuses(session, list(calls), now)

    wanted: set[tuple[str, int, int | None]] = set()
    for call in calls:
        status, outcome = statuses[call.id], call.analysis.ai_outcome
        for match in call.matches:
            if match.status == MatchStatus.NEEDS_REVIEW:
                wanted.add((ReviewKind.MATCH, call.id, match.id))
            if match.status == MatchStatus.CONFIRMED and outcome == Outcome.LOST:
                wanted.add((ReviewKind.PAID_BUT_AI_LOST, call.id, match.id))
        if status == DealStatus.UNIDENTIFIED:
            wanted.add((ReviewKind.UNIDENTIFIED, call.id, None))
        elif (
            outcome == Outcome.CLOSED_ON_CALL
            and status in (DealStatus.AWAITING_PAYMENT, DealStatus.NO_PURCHASE)
            and now - aware(call.started_at) >= discrepancy_age
        ):
            wanted.add((ReviewKind.AI_CLOSED_NO_PAYMENT, call.id, None))

    new_items = []
    for kind, call_id, match_id in sorted(wanted, key=lambda w: (w[1], w[0])):
        if _open_item(session, kind, call_id, match_id) is None:
            item = ReviewItem(kind=kind, call_id=call_id, match_id=match_id, resolved=False)
            session.add(item)
            new_items.append(item)

    resolved = []
    recent_ids = {c.id for c in calls}
    for item in session.scalars(select(ReviewItem).where(ReviewItem.resolved.is_(False))):
        if item.call_id in recent_ids and (item.kind, item.call_id, item.match_id) not in wanted:
            item.resolved, item.resolution = True, "Resolved automatically: no longer applies"
            resolved.append(item)
    session.flush()
    return new_items, resolved


def _resolve(item: ReviewItem, verb: str, user: str | None) -> None:
    item.resolved = True
    item.resolution = f"{verb} by <@{user}>" if user else verb


def apply_review_action(session: Session, item_id: int, action: str, user: str | None) -> ReviewItem:
    """action: confirm | reject | dismiss."""
    item = session.get(ReviewItem, item_id)
    if item is None:
        raise ReviewError("This review item no longer exists.")
    if item.resolved:
        return item
    if action in ("confirm", "reject"):
        if item.match is None:
            raise ReviewError("There is no payment match to confirm or reject here.")
        item.match.status = MatchStatus.CONFIRMED if action == "confirm" else MatchStatus.REJECTED
        item.match.reviewed_by, item.match.reviewed_at = user, datetime.now(UTC)
        _resolve(item, "Confirmed" if action == "confirm" else "Rejected", user)
    elif action == "dismiss":
        _resolve(item, "Dismissed", user)
    else:
        raise ReviewError(f"Unknown action {action}")
    session.flush()
    return item


def find_payment(session: Session, call: Call, ref: str) -> Payment:
    """Find a payment by Airtable record ID (rec...) or payer email (first payment after the call)."""
    ref = ref.strip()
    if ref.startswith("rec"):
        payment = session.scalar(select(Payment).where(Payment.airtable_record_id == ref))
        if payment is None:
            raise ReviewError(f"No synced Airtable record {ref}. Check the ID, or wait for the next sync.")
        return payment
    email = normalize_email(ref)
    if email is None:
        raise ReviewError("Enter an Airtable record ID (rec…) or the payer's email address.")
    payments = session.scalars(
        select(Payment).where(Payment.email_normalized == email).order_by(Payment.paid_at)
    ).all()
    after_call = [p for p in payments if aware(p.paid_at) + SAME_DAY_GRACE >= aware(call.started_at)]
    if not after_call:
        raise ReviewError(f"No payment from {ref} on or after this call was found in Airtable.")
    return after_call[0]


def link_payment(session: Session, call_id: int, ref: str, user: str | None, item_id: int | None = None) -> DealMatch:
    """Manually attribute a payment to a call. The payment is unlinked from any other call."""
    call = session.get(Call, call_id)
    if call is None:
        raise ReviewError(f"Call #{call_id} not found.")
    payment = find_payment(session, call, ref)
    now = datetime.now(UTC)

    match = None
    for existing in payment.matches:
        if existing.call_id == call.id:
            match = existing
        elif existing.status != MatchStatus.REJECTED:
            existing.status, existing.reviewed_by, existing.reviewed_at = MatchStatus.REJECTED, user, now
    if match is None:
        match = DealMatch(payment=payment, call=call, method="manual", confidence="high", status=MatchStatus.CONFIRMED)
        session.add(match)
    match.method, match.status, match.reviewed_by, match.reviewed_at = "manual", MatchStatus.CONFIRMED, user, now

    if item_id is not None and (item := session.get(ReviewItem, item_id)) and not item.resolved:
        _resolve(item, f"Payment {payment.airtable_record_id} linked", user)
    session.flush()
    return match
