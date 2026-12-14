"""Discover ended Meet conferences, fetch transcripts, analyze them with Claude, store results."""

import logging
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.analysis.analyzer import analyze_call
from app.analysis.prompts import PROMPT_VERSION
from app.config import get_settings
from app.db.models import (
    Call,
    CallAnalysis,
    CallParticipant,
    CallStatus,
    Rep,
    Transcript,
    TranscriptSource,
)
from app.google import calendar, drive
from app.google.meet import ConferenceRecord, MeetClient
from app.deals.normalize import extract_phones
from app.pipeline.classify import is_internal, sales_call_skip_reason
from app.transcription import deepgram
from app.transcription.segments import render_transcript, segments_from_meet

log = logging.getLogger(__name__)

FINAL_STATUSES = {CallStatus.ANALYZED, CallStatus.SKIPPED, CallStatus.NO_RECORDING}


class AwaitingArtifacts(Exception):
    """The meeting ended but its transcript or recording is not ready yet."""


class NoRecording(Exception):
    """The meeting has no usable transcript or recording."""


def poll_calls(session: Session, since: datetime | None = None) -> dict[str, int]:
    """Process every ended conference since `since` for every active rep. Returns status counts."""
    settings = get_settings()
    since = since or datetime.now(UTC) - timedelta(hours=settings.poll_lookback_hours)
    reps = session.scalars(select(Rep).where(Rep.active, Rep.takes_calls)).all()
    counts: dict[str, int] = {}

    for rep in reps:
        try:
            meet = MeetClient(rep.google_email)
            records = meet.list_conference_records(since)
        except Exception:
            log.exception("Could not list Meet conferences for %s", rep.google_email)
            counts["rep_errors"] = counts.get("rep_errors", 0) + 1
            continue

        for record in records:
            status = process_record(session, meet, rep, record)
            if status:
                counts[status] = counts.get(status, 0) + 1
                session.commit()
    return counts


def process_record(session: Session, meet: MeetClient, rep: Rep, record: ConferenceRecord) -> str | None:
    """Advance one conference through the pipeline. Returns the resulting status, or None if untouched."""
    settings = get_settings()
    if record.end_time is None:
        return None  # still in progress

    call = session.scalar(select(Call).where(Call.conference_record == record.name))
    if call and (call.status in FINAL_STATUSES or call.attempts >= settings.max_processing_attempts):
        return None

    if call is None:
        call = Call(
            conference_record=record.name,
            rep=rep,
            started_at=record.start_time,
            ended_at=record.end_time,
            duration_sec=int((record.end_time - record.start_time).total_seconds()),
            status=CallStatus.AWAITING_ARTIFACTS,
            attempts=0,
        )
        session.add(call)

    try:
        if not call.participants:
            skip_reason = _attach_calendar_details(session, meet, rep, call, record)
            if skip_reason:
                call.status, call.status_reason = CallStatus.SKIPPED, skip_reason
                return call.status
        if call.transcript is None:
            _fetch_transcript(meet, rep, record, call)
        analyze_and_classify(call)
    except AwaitingArtifacts as waiting:
        call.status, call.status_reason = CallStatus.AWAITING_ARTIFACTS, str(waiting)
    except NoRecording as missing:
        call.status, call.status_reason = CallStatus.NO_RECORDING, str(missing)
    except Exception as exc:
        log.exception("Failed to process %s", record.name)
        call.attempts += 1
        call.status, call.status_reason = CallStatus.FAILED, f"{type(exc).__name__}: {exc}"[:2000]
    return call.status


def _attach_calendar_details(
    session: Session, meet: MeetClient, rep: Rep, call: Call, record: ConferenceRecord
) -> str | None:
    """Link the call to its calendar event and store attendees. Returns a skip reason for non-sales calls."""
    settings = get_settings()
    call.meeting_code = call.meeting_code or meet.get_meeting_code(record.space)
    event = (
        calendar.find_event_for_meeting(rep.google_email, call.meeting_code, call.started_at)
        if call.meeting_code
        else None
    )
    skip_reason = sales_call_skip_reason(event, settings.company_domain_list, settings.sales_title_keyword_list)
    if event is None:
        return skip_reason

    call.calendar_event_id = event.id
    call.title = event.title
    phones = extract_phones(event.description)
    call.prospect_phone = phones[0] if phones else None
    # The organizer owns the deal when they are a different rep than the account we polled.
    if event.organizer_email and event.organizer_email.lower() != rep.google_email.lower():
        organizer = session.scalar(select(Rep).where(Rep.google_email == event.organizer_email.lower()))
        if organizer:
            call.rep = organizer
    for attendee in event.attendees:
        call.participants.append(
            CallParticipant(
                name=attendee.name,
                email=attendee.email,
                is_internal=is_internal(attendee.email, settings.company_domain_list),
                source="calendar",
            )
        )
    return skip_reason


def _fetch_transcript(meet: MeetClient, rep: Rep, record: ConferenceRecord, call: Call) -> None:
    settings = get_settings()
    waited = datetime.now(UTC) - record.end_time
    wait_limit = timedelta(minutes=settings.transcript_wait_minutes)

    recordings = meet.list_recordings(record.name)
    ready_recording = next((r for r in recordings if r.ready), None)
    if ready_recording and ready_recording.file_id:
        call.recording_file_id = ready_recording.file_id
        call.recording_url = ready_recording.export_uri or drive.recording_view_url(ready_recording.file_id)

    transcripts = meet.list_transcripts(record.name)
    ready_transcript = next((t for t in transcripts if t.ready), None)
    if ready_transcript:
        entries = meet.list_transcript_entries(ready_transcript.name)
        segments = segments_from_meet(entries, meet.participant_names(record.name), record.start_time)
        if segments:
            _store_transcript(call, segments, TranscriptSource.MEET)
            return

    # Meet can take a while to publish transcripts, so give it time before falling back.
    if waited < wait_limit:
        raise AwaitingArtifacts("waiting for Meet transcript")
    if ready_recording is None:
        raise NoRecording("meeting was not recorded or transcribed")

    if settings.transcription_provider != "deepgram":
        raise NoRecording("no Meet transcript and fallback transcription is disabled")

    with tempfile.TemporaryDirectory() as tmp:
        path = drive.download_file(rep.google_email, ready_recording.file_id, Path(tmp) / "recording.mp4")
        segments = deepgram.transcribe_file(path)
    _store_transcript(call, segments, TranscriptSource.DEEPGRAM)


def analyze_and_classify(call: Call) -> None:
    """Analyze a call that has a transcript and set its final status."""
    _analyze(call)
    if call.analysis.is_sales_call:
        call.status, call.status_reason = CallStatus.ANALYZED, None
    else:
        call.status, call.status_reason = CallStatus.SKIPPED, "analysis: not a sales conversation"


def _store_transcript(call: Call, segments: list[dict], source: TranscriptSource) -> None:
    call.transcript = Transcript(segments=segments, full_text=render_transcript(segments))
    call.transcript_source = source
    call.status = CallStatus.TRANSCRIBED


def call_metadata(call: Call) -> dict[str, str]:
    externals = call.external_participants
    return {
        "Call title": call.title or "",
        "Call date": call.started_at.date().isoformat(),
        "Duration (minutes)": str(round((call.duration_sec or 0) / 60)),
        "Sales rep": call.rep.name if call.rep else "",
        "Prospect attendees": "; ".join(f"{p.name or ''} <{p.email}>".strip() for p in externals),
        "Other internal attendees": "; ".join(
            p.email for p in call.participants if p.is_internal and (not call.rep or p.email != call.rep.google_email)
        ),
    }


def _analyze(call: Call) -> None:
    result, model = analyze_call(call_metadata(call), call.transcript.full_text)
    # Fall back to the calendar attendee when the transcript didn't reveal the prospect's email.
    calendar_email = next((p.email for p in call.external_participants if p.email), None)
    call.analysis = CallAnalysis(
        is_sales_call=result.is_sales_call,
        summary=result.summary,
        prospect_name=result.prospect_name or next((p.name for p in call.external_participants if p.name), None),
        prospect_company=result.prospect_company or None,
        prospect_email=(result.prospect_email or calendar_email or "").lower() or None,
        ai_outcome=result.outcome,
        outcome_evidence=result.outcome_evidence,
        primary_objection_category=result.primary_objection_category,
        objections=[o.model_dump(mode="json") for o in result.objections],
        not_closed_reasons=result.not_closed_reasons,
        next_steps=result.next_steps,
        model=model,
        prompt_version=PROMPT_VERSION,
    )
