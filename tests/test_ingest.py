from datetime import UTC, datetime, timedelta

import pytest

from app.analysis.schema import AnalysisResult
from app.db.models import CallStatus, Rep
from app.google.calendar import Attendee, CalendarEvent
from app.google.meet import Artifact, ConferenceRecord
from app.pipeline import ingest

ENDED_LONG_AGO = datetime.now(UTC) - timedelta(hours=5)
ENDED_JUST_NOW = datetime.now(UTC) - timedelta(minutes=5)


class FakeMeet:
    def __init__(self, transcripts=(), recordings=(), entries=()):
        self.transcripts, self.recordings, self.entries = list(transcripts), list(recordings), list(entries)

    def get_meeting_code(self, space):
        return "abc-defg-hij"

    def list_recordings(self, record_name):
        return self.recordings

    def list_transcripts(self, record_name):
        return self.transcripts

    def list_transcript_entries(self, name):
        return self.entries

    def participant_names(self, record_name):
        return {"p/1": "John Smith", "p/2": "Jane Buyer"}


def _record(end: datetime) -> ConferenceRecord:
    return ConferenceRecord(name="conferenceRecords/r1", space="spaces/s1", start_time=end - timedelta(minutes=30), end_time=end)


def _analysis(outcome="closed_on_call", is_sales_call=True) -> AnalysisResult:
    return AnalysisResult(
        is_sales_call=is_sales_call, summary="Jane bought the annual plan.", prospect_name="", prospect_company="Buyer Co",
        prospect_email="", outcome=outcome, outcome_evidence="I'll pay today", objections=[],
        primary_objection_category="none", not_closed_reasons=[], next_steps=["Send invoice"],
    )


@pytest.fixture
def rep(session):
    rep = Rep(name="John Smith", google_email="john@acme.com", role="rep", active=True, takes_calls=True)
    session.add(rep)
    session.flush()
    return rep


@pytest.fixture
def external_event(monkeypatch):
    event = CalendarEvent(
        id="evt1", title="Discovery call", organizer_email="john@acme.com",
        attendees=[Attendee("john@acme.com", "John Smith", True), Attendee("jane@buyer.co", "Jane Buyer")],
    )
    monkeypatch.setattr(ingest.calendar, "find_event_for_meeting", lambda *a: event)
    return event


@pytest.fixture
def fake_claude(monkeypatch):
    calls = []

    def analyze(metadata, transcript):
        calls.append((metadata, transcript))
        return _analysis(), "claude-opus-5-5"

    monkeypatch.setattr(ingest, "analyze_call", analyze)
    return calls


TRANSCRIPT_ENTRIES = [
    {"participant": "p/1", "text": "Shall we get you started?", "startTime": "2026-12-01T15:00:05Z"},
    {"participant": "p/2", "text": "Yes, I'll pay today.", "startTime": "2026-12-01T15:00:09Z"},
]


def test_call_with_meet_transcript_is_analyzed(session, rep, external_event, fake_claude):
    meet = FakeMeet(
        transcripts=[Artifact("t1", "FILE_GENERATED", "doc1", None)],
        recordings=[Artifact("rec1", "FILE_GENERATED", "file1", None)],
        entries=TRANSCRIPT_ENTRIES,
    )
    status = ingest.process_record(session, meet, rep, _record(ENDED_LONG_AGO))
    session.flush()

    assert status == CallStatus.ANALYZED
    call = session.scalars(ingest.select(ingest.Call)).one()
    assert call.title == "Discovery call"
    assert call.recording_url == "https://drive.google.com/file/d/file1/view"
    assert call.transcript_source == "meet"
    assert "Jane Buyer: Yes, I'll pay today." in call.transcript.full_text
    assert [p.email for p in call.external_participants] == ["jane@buyer.co"]
    # Prospect name/email fall back to the calendar attendee when the transcript didn't reveal them.
    assert call.analysis.prospect_name == "Jane Buyer"
    assert call.analysis.prospect_email == "jane@buyer.co"
    assert call.analysis.ai_outcome == "closed_on_call"
    metadata, _ = fake_claude[0]
    assert metadata["Sales rep"] == "John Smith"
    assert "jane@buyer.co" in metadata["Prospect attendees"]


def test_call_waits_for_transcript_then_completes(session, rep, external_event, fake_claude):
    meet = FakeMeet(transcripts=[Artifact("t1", "STARTED", None, None)])
    assert ingest.process_record(session, meet, rep, _record(ENDED_JUST_NOW)) == CallStatus.AWAITING_ARTIFACTS
    assert not fake_claude

    meet.transcripts = [Artifact("t1", "FILE_GENERATED", "doc1", None)]
    meet.entries = TRANSCRIPT_ENTRIES
    assert ingest.process_record(session, meet, rep, _record(ENDED_JUST_NOW)) == CallStatus.ANALYZED
    assert len(fake_claude) == 1


def test_analyzed_call_is_not_processed_twice(session, rep, external_event, fake_claude):
    meet = FakeMeet(transcripts=[Artifact("t1", "FILE_GENERATED", "d", None)], entries=TRANSCRIPT_ENTRIES)
    ingest.process_record(session, meet, rep, _record(ENDED_LONG_AGO))
    assert ingest.process_record(session, meet, rep, _record(ENDED_LONG_AGO)) is None
    assert len(fake_claude) == 1


def test_internal_meeting_is_skipped(session, rep, monkeypatch, fake_claude):
    event = CalendarEvent(id="e", title="1:1", organizer_email="john@acme.com", attendees=[Attendee("sarah@acme.com", "Sarah")])
    monkeypatch.setattr(ingest.calendar, "find_event_for_meeting", lambda *a: event)
    assert ingest.process_record(session, FakeMeet(), rep, _record(ENDED_LONG_AGO)) == CallStatus.SKIPPED
    assert not fake_claude


def test_unrecorded_call_after_wait_window(session, rep, external_event, fake_claude):
    assert ingest.process_record(session, FakeMeet(), rep, _record(ENDED_LONG_AGO)) == CallStatus.NO_RECORDING


def test_recording_without_transcript_and_fallback_disabled(session, rep, external_event, fake_claude):
    meet = FakeMeet(recordings=[Artifact("rec1", "FILE_GENERATED", "file1", None)])
    assert ingest.process_record(session, meet, rep, _record(ENDED_LONG_AGO)) == CallStatus.NO_RECORDING
    call = session.scalars(ingest.select(ingest.Call)).one()
    assert "fallback transcription is disabled" in call.status_reason
    assert call.recording_url  # still linked so someone can watch it


def test_claude_failure_marks_call_failed_and_counts_attempt(session, rep, external_event, monkeypatch):
    def boom(*a):
        raise RuntimeError("API down")

    monkeypatch.setattr(ingest, "analyze_call", boom)
    meet = FakeMeet(transcripts=[Artifact("t1", "FILE_GENERATED", "d", None)], entries=TRANSCRIPT_ENTRIES)
    assert ingest.process_record(session, meet, rep, _record(ENDED_LONG_AGO)) == CallStatus.FAILED
    call = session.scalars(ingest.select(ingest.Call)).one()
    assert call.attempts == 1 and "API down" in call.status_reason
    assert call.transcript is not None  # retry will reuse the transcript instead of re-fetching


def test_non_sales_conversation_flagged_by_claude_is_skipped(session, rep, external_event, monkeypatch):
    monkeypatch.setattr(ingest, "analyze_call", lambda *a: (_analysis(is_sales_call=False), "m"))
    meet = FakeMeet(transcripts=[Artifact("t1", "FILE_GENERATED", "d", None)], entries=TRANSCRIPT_ENTRIES)
    assert ingest.process_record(session, meet, rep, _record(ENDED_LONG_AGO)) == CallStatus.SKIPPED
