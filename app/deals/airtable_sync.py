"""Mirror Airtable payment records into the payments table."""

import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import Payment
from app.deals.normalize import normalize_email, normalize_phone

log = logging.getLogger(__name__)


@dataclass
class SyncSummary:
    created: int = 0
    updated: int = 0
    deleted: int = 0
    skipped: int = 0


def fetch_records() -> list[dict[str, Any]]:
    from pyairtable import Api

    settings = get_settings()
    if not settings.airtable_enabled:
        raise RuntimeError("Airtable is not configured (AIRTABLE_TOKEN, AIRTABLE_BASE_ID, AIRTABLE_TABLE)")
    table = Api(settings.airtable_token.get_secret_value()).table(settings.airtable_base_id, settings.airtable_table)
    options = {}
    if settings.airtable_view:
        options["view"] = settings.airtable_view
    if settings.airtable_filter_formula:
        options["formula"] = settings.airtable_filter_formula
    return table.all(**options)


def _first(value: Any) -> Any:
    """Lookup and linked fields come back as lists; use the first value."""
    if isinstance(value, list):
        return value[0] if value else None
    return value


def _text(value: Any) -> str | None:
    value = _first(value)
    if value is None:
        return None
    if isinstance(value, dict):  # e.g. collaborator fields
        value = value.get("email") or value.get("name")
    text = str(value).strip()
    return text or None


def parse_amount(value: Any) -> Decimal | None:
    value = _first(value)
    if value is None or value == "":
        return None
    if isinstance(value, int | float):
        return Decimal(str(value))
    cleaned = re.sub(r"[^\d.\-]", "", str(value))
    try:
        return Decimal(cleaned) if cleaned else None
    except InvalidOperation:
        return None


def parse_paid_at(value: Any, created_time: str, tz: str) -> datetime:
    """Airtable dates are 'YYYY-MM-DD' or ISO timestamps. Date-only values become midnight in the company timezone."""
    value = _first(value)
    if isinstance(value, str) and value.strip():
        text = value.strip()
        try:
            if len(text) == 10:
                return datetime.combine(date.fromisoformat(text), time.min, tzinfo=ZoneInfo(tz))
            return datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            log.warning("Unparseable payment date %r; using record created time", text)
    return datetime.fromisoformat(created_time.replace("Z", "+00:00"))


def sync_payments(session: Session, records: list[dict[str, Any]]) -> SyncSummary:
    """Upsert payments from Airtable records and delete payments whose records no longer exist."""
    settings = get_settings()
    summary = SyncSummary()
    existing = {p.airtable_record_id: p for p in session.scalars(select(Payment))}
    seen = set()

    for record in records:
        fields = record.get("fields", {})
        email = _text(fields.get(settings.airtable_email_field))
        phone = _text(fields.get(settings.airtable_phone_field))
        name = _text(fields.get(settings.airtable_name_field))
        if not (email or phone or name):
            summary.skipped += 1
            continue
        seen.add(record["id"])

        payment = existing.get(record["id"])
        if payment is None:
            payment = Payment(airtable_record_id=record["id"])
            session.add(payment)
            summary.created += 1
        else:
            summary.updated += 1
        payment.email = email
        payment.email_normalized = normalize_email(email)
        payment.phone = phone
        payment.phone_normalized = normalize_phone(phone)
        payment.name = name
        payment.amount = parse_amount(fields.get(settings.airtable_amount_field))
        payment.product = _text(fields.get(settings.airtable_product_field)) if settings.airtable_product_field else None
        payment.paid_at = parse_paid_at(fields.get(settings.airtable_date_field), record["createdTime"], settings.timezone)

    for record_id, payment in existing.items():
        if record_id not in seen:
            session.delete(payment)
            summary.deleted += 1
    session.flush()
    return summary
