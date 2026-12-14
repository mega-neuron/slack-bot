"""Import a call from a transcript file instead of Google Meet (other meeting tools, or test data).

File format: a header, a line with `---`, then the conversation, one turn per line.

    title: Discovery call - Brightside Dental
    date: 2026-12-14 10:00          # in TIMEZONE
    duration: 25                    # minutes, optional
    rep: jay@yourcompany.com        # rep email or name from reps.yaml
    prospect: Ann Park <ann.park@gmail.com>   # repeatable; the email is optional
    attendee: Maria <maria@yourcompany.com>   # optional, repeatable; internal or external by domain
    phone: +63 917 123 4567         # optional, prospect phone for payment matching
    recording: https://...          # optional link shown in Slack
    ---
    [00:00] Jay: Hi Ann, thanks for joining.
    [00:12] Ann Park: Happy to be here.

Timestamps are optional; lines without a `Speaker:` prefix continue the previous turn.
"""

import hashlib
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import Call, CallParticipant, CallStatus, Rep, TranscriptSource
from app.deals.normalize import extract_phones
from app.pipeline.classify import is_internal
from app.pipeline.ingest import _store_transcript, analyze_and_classify

log = logging.getLogger(__name__)

PERSON_RE = re.compile(r"^\s*(?P<name>[^<]*?)\s*(?:<(?P<email>[^>]+)>)?\s*$")
TIMESTAMP_LINE_RE = re.compile(r"^\[?(?P<ts>\d{1,2}:\d{2}(?::\d{2})?)\]?\s+(?P<speaker>[^:]{1,80}):\s*(?P<text>.*)$")
PLAIN_LINE_RE = re.compile(r"^(?P<speaker>[^:\[\]]{1,60}):\s*(?P<text>.+)$")
DEFAULT_TURN_SECONDS = 20.0


class CallFileError(ValueError):
    """The call file is missing something or can't be read."""


@dataclass
class Person:
    name: str | None
    email: str | None


@dataclass
class CallFile:
    title: str
    started_at: datetime
    rep: str
    duration_min: int | None = None
    prospects: list[Person] = field(default_factory=list)
    attendees: list[Person] = field(default_factory=list)
    phone: str | None = None
    recording: str | None = None
    segments: list[dict] = field(default_factory=list)


def _person(value: str) -> Person:
    match = PERSON_RE.match(value)
    name, email = (match["name"] or None, (match["email"] or "").strip().lower() or None) if match else (value, None)
    if name and "@" in name and not email:  # a bare email address
        name, email = None, name.lower()
    return Person(name=name, email=email)


def _seconds(ts: str) -> float:
    parts = [int(p) for p in ts.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    return parts[0] * 3600 + parts[1] * 60 + parts[2]


def parse_call_file(text: str, tz: str) -> CallFile:
    head, sep, body = text.partition("\n---")
    if not sep:
        raise CallFileError("missing the '---' line between the header and the conversation")
    headers: dict[str, list[str]] = {}
    for line in head.splitlines():
        line = re.split(r"\s+#", line, maxsplit=1)[0].strip()  # allow "value  # comment"
        if not line or ":" not in line:
            continue
        key, value = line.split(":", 1)
        headers.setdefault(key.strip().lower(), []).append(value.strip())

    def one(key: str, required: bool = True) -> str | None:
        values = headers.get(key)
        if not values or not values[0]:
            if required:
                raise CallFileError(f"header '{key}:' is missing")
            return None
        return values[0]

    try:
        started_at = datetime.strptime(one("date"), "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo(tz))
    except ValueError as exc:
        raise CallFileError("header 'date:' must look like 2026-12-14 10:00") from exc
    duration = one("duration", required=False)

    segments: list[dict] = []
    clock = 0.0
    for raw in body.splitlines():
        line = raw.strip()
        if not line or line == "---":
            continue
        match = TIMESTAMP_LINE_RE.match(line) or PLAIN_LINE_RE.match(line)
        if match:
            start = _seconds(match["ts"]) if "ts" in match.groupdict() and match["ts"] else clock
            segments.append({"speaker": match["speaker"].strip(), "start": float(start), "text": match["text"].strip()})
            clock = start + DEFAULT_TURN_SECONDS
        elif segments:
            segments[-1]["text"] += " " + line
    if not segments:
        raise CallFileError("the conversation after '---' is empty")

    return CallFile(
        title=one("title", required=False) or "Imported call",
        started_at=started_at,
        rep=one("rep"),
        duration_min=int(duration) if duration and duration.isdigit() else None,
        prospects=[_person(v) for v in headers.get("prospect", []) if v],
        attendees=[_person(v) for v in headers.get("attendee", []) if v],
        phone=one("phone", required=False),
        recording=one("recording", required=False),
        segments=segments,
    )


def _find_rep(session: Session, ref: str) -> Rep:
    ref = ref.strip()
    rep = session.scalar(
        select(Rep).where(Rep.active, (func.lower(Rep.google_email) == ref.lower()) | (func.lower(Rep.name) == ref.lower()))
    )
    if rep is None:
        raise CallFileError(f"rep '{ref}' is not in reps.yaml (use their email or exact name, then run sync-reps)")
    return rep


def import_call_file(session: Session, path: Path) -> tuple[Call, bool]:
    """Import and analyze one call file. Returns (call, created); importing the same file twice is a no-op."""
    settings = get_settings()
    text = path.read_text(encoding="utf-8-sig")
    record = "import/" + hashlib.sha1(text.strip().encode("utf-8")).hexdigest()[:16]
    existing = session.scalar(select(Call).where(Call.conference_record == record))
    if existing and existing.status != CallStatus.FAILED:
        return existing, False

    parsed = parse_call_file(text, settings.timezone)
    rep = _find_rep(session, parsed.rep)
    domains = settings.company_domain_list
    duration = parsed.duration_min * 60 if parsed.duration_min else int(parsed.segments[-1]["start"]) + 60

    call = existing or Call(conference_record=record, attempts=0)
    call.rep = rep
    call.title = parsed.title
    call.started_at = parsed.started_at
    call.ended_at = parsed.started_at + timedelta(seconds=duration)
    call.duration_sec = duration
    call.recording_url = parsed.recording
    phones = extract_phones(parsed.phone)
    call.prospect_phone = phones[0] if phones else None
    call.participants = [CallParticipant(name=rep.name, email=rep.google_email, is_internal=True, source="import")]
    for p in parsed.prospects:
        call.participants.append(CallParticipant(name=p.name, email=p.email, is_internal=False, source="import"))
    for p in parsed.attendees:
        internal = bool(p.email) and is_internal(p.email, domains)
        call.participants.append(CallParticipant(name=p.name, email=p.email, is_internal=internal, source="import"))
    if existing is None:
        session.add(call)

    keywords = settings.sales_title_keyword_list
    if not call.external_participants:
        call.status, call.status_reason = CallStatus.SKIPPED, "no external attendees"
    elif keywords and not any(k in parsed.title.lower() for k in keywords):
        call.status, call.status_reason = CallStatus.SKIPPED, f"title '{parsed.title}' matches none of the sales keywords"
    else:
        _store_transcript(call, parsed.segments, TranscriptSource.IMPORT)
        try:
            analyze_and_classify(call)
        except Exception as exc:
            log.exception("Failed to analyze imported call %s", path)
            call.attempts += 1
            call.status, call.status_reason = CallStatus.FAILED, f"{type(exc).__name__}: {exc}"[:2000]
    return call, True
