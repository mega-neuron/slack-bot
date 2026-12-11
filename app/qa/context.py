"""Context given to the question bot: what "this week" means today, and which calls a message points at."""

import re
from datetime import date, timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.db.models import Call

CALL_ID_RE = re.compile(r"(?:#|\bcall\s*(?:id\s*)?#?)(\d{1,7})\b", re.IGNORECASE)
DRIVE_FILE_RE = re.compile(r"drive\.google\.com/(?:file/d/|open\?id=)([\w-]{10,})")
MEETING_CODE_RE = re.compile(r"\b([a-z]{3}-[a-z]{4}-[a-z]{3})\b")
SLACK_MENTION_RE = re.compile(r"<@[A-Z0-9]+>")


def strip_mentions(text: str) -> str:
    return SLACK_MENTION_RE.sub("", text).strip()


def date_ranges(today: date) -> dict[str, tuple[date, date]]:
    """Named date ranges (inclusive) the model can use to interpret relative dates."""
    monday = today - timedelta(days=today.weekday())
    first_of_month = today.replace(day=1)
    last_month_end = first_of_month - timedelta(days=1)
    # Weekly report week: the most recent full Saturday–Friday.
    last_friday = today - timedelta(days=(today.weekday() - 4) % 7 or 7)
    return {
        "today": (today, today),
        "yesterday": (today - timedelta(days=1), today - timedelta(days=1)),
        "this week (Mon–today)": (monday, today),
        "last week (Mon–Sun)": (monday - timedelta(days=7), monday - timedelta(days=1)),
        "last 7 days": (today - timedelta(days=6), today),
        "last report week (Sat–Fri)": (last_friday - timedelta(days=6), last_friday),
        "this month": (first_of_month, today),
        "last month": (last_month_end.replace(day=1), last_month_end),
        "last 30 days": (today - timedelta(days=29), today),
    }


def render_date_context(today: date, tz: str) -> str:
    lines = [f"Today is {today:%A %Y-%m-%d} ({tz})."]
    lines += [f"- {name}: {start} to {end}" for name, (start, end) in date_ranges(today).items()]
    return "\n".join(lines)


def referenced_call_ids(session: Session, text: str) -> list[int]:
    """Call IDs (#123), recording links, or Meet codes mentioned in the message, resolved to call IDs."""
    ids = {int(m) for m in CALL_ID_RE.findall(text)}
    file_ids = DRIVE_FILE_RE.findall(text)
    codes = MEETING_CODE_RE.findall(text.lower())
    if file_ids or codes:
        conditions = []
        if file_ids:
            conditions.append(Call.recording_file_id.in_(file_ids))
        if codes:
            conditions.append(Call.meeting_code.in_(codes))
        ids.update(session.scalars(select(Call.id).where(or_(*conditions))))
    existing = session.scalars(select(Call.id).where(Call.id.in_(ids))).all() if ids else []
    return sorted(existing)
