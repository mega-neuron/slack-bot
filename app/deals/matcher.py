"""Attribute Airtable payments to the sales call that won them.

For each payment not yet attributed, look at analyzed calls in the attribution window before the
payment and match the payer to the call's prospect, in priority order:

  1. email  - payer email equals a prospect email (calendar attendee or stated on the call)  -> confirmed
  2. phone  - payer phone equals the phone on the calendar invite                             -> confirmed
  3. domain_name - same company email domain and a near-identical name                       -> needs review
  4. name   - near-identical name only                                                        -> needs review

The strongest method wins; among equally strong candidates the most recent call before the
payment gets the credit. Rejected call/payment pairs are never proposed again.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.config import get_settings
from app.db.models import Call, CallStatus, DealMatch, MatchStatus, Payment
from app.deals.normalize import email_domain, is_free_mail, name_similarity, normalize_email, normalize_phone

NAME_THRESHOLD = 0.9
# Payment dates are often date-only (midnight), so allow a call later on the same day.
SAME_DAY_GRACE = timedelta(days=1)

METHODS = {  # method -> (rank, confidence, status)
    "email": (4, "high", MatchStatus.CONFIRMED),
    "phone": (3, "high", MatchStatus.CONFIRMED),
    "domain_name": (2, "medium", MatchStatus.NEEDS_REVIEW),
    "name": (1, "low", MatchStatus.NEEDS_REVIEW),
}


def aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


@dataclass
class Identity:
    emails: set[str] = field(default_factory=set)
    phones: set[str] = field(default_factory=set)
    names: set[str] = field(default_factory=set)

    @property
    def company_domains(self) -> set[str]:
        return {d for d in (email_domain(e) for e in self.emails) if d and not is_free_mail(d)}

    @property
    def checkable(self) -> bool:
        """Payments can only be checked reliably with an email or phone."""
        return bool(self.emails or self.phones)


def call_identity(call: Call) -> Identity:
    identity = Identity()
    for p in call.external_participants:
        if email := normalize_email(p.email):
            identity.emails.add(email)
        if p.name:
            identity.names.add(p.name)
    if call.analysis:
        if email := normalize_email(call.analysis.prospect_email):
            identity.emails.add(email)
        if call.analysis.prospect_name:
            identity.names.add(call.analysis.prospect_name)
    if phone := normalize_phone(call.prospect_phone):
        identity.phones.add(phone)
    return identity


def match_method(payment: Payment, identity: Identity) -> str | None:
    if payment.email_normalized and payment.email_normalized in identity.emails:
        return "email"
    if payment.phone_normalized and payment.phone_normalized in identity.phones:
        return "phone"
    name_match = any(name_similarity(payment.name, n) >= NAME_THRESHOLD for n in identity.names)
    if name_match and email_domain(payment.email_normalized) in identity.company_domains:
        return "domain_name"
    if name_match:
        return "name"
    return None


@dataclass
class MatchSummary:
    confirmed: int = 0
    needs_review: int = 0
    unmatched_payments: int = 0


def match_payments(session: Session) -> MatchSummary:
    window = timedelta(days=get_settings().attribution_window_days)
    summary = MatchSummary()

    attributed = set(
        session.scalars(
            select(DealMatch.payment_id).where(DealMatch.status.in_([MatchStatus.CONFIRMED, MatchStatus.NEEDS_REVIEW]))
        )
    )
    rejected = {
        (payment_id, call_id)
        for payment_id, call_id in session.execute(
            select(DealMatch.payment_id, DealMatch.call_id).where(DealMatch.status == MatchStatus.REJECTED)
        )
    }
    payments = [p for p in session.scalars(select(Payment).order_by(Payment.paid_at)) if p.id not in attributed]
    if not payments:
        return summary

    calls = session.scalars(
        select(Call)
        .where(
            Call.status == CallStatus.ANALYZED,
            Call.started_at >= min(aware(p.paid_at) for p in payments) - window,
            Call.started_at <= max(aware(p.paid_at) for p in payments) + SAME_DAY_GRACE,
        )
        .options(selectinload(Call.participants), selectinload(Call.analysis))
    ).all()
    identities = {c.id: call_identity(c) for c in calls}

    for payment in payments:
        paid_at = aware(payment.paid_at)
        best: tuple[int, datetime, Call, str] | None = None
        for call in calls:
            started = aware(call.started_at)
            if not (paid_at - window <= started <= paid_at + SAME_DAY_GRACE) or (payment.id, call.id) in rejected:
                continue
            method = match_method(payment, identities[call.id])
            if method and (best is None or (METHODS[method][0], started) > best[:2]):
                best = (METHODS[method][0], started, call, method)

        if best is None:
            summary.unmatched_payments += 1
            continue
        _, _, call, method = best
        _, confidence, status = METHODS[method]
        session.add(DealMatch(payment=payment, call=call, method=method, confidence=confidence, status=status))
        if status == MatchStatus.CONFIRMED:
            summary.confirmed += 1
        else:
            summary.needs_review += 1
    session.flush()
    return summary
