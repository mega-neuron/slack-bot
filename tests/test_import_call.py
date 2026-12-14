import pytest

from app.analysis.schema import AnalysisResult
from app.db.models import CallStatus, Rep
from app.pipeline import ingest
from app.pipeline.import_call import CallFileError, import_call_file, parse_call_file

CALL = """title: Discovery call - Buyer Co
date: 2026-12-14 10:00
duration: 25
rep: john@acme.com
prospect: Jane Buyer <Jane@Buyer.co>
phone: +1 (555) 010-2030   # from the booking form
recording: https://example.com/rec#t=1
---
[00:00] John Smith: Hi Jane, thanks for joining.
[00:15] Jane Buyer: Happy to. Our quoting is too slow.
It takes two days.
[01:05] Jane Buyer: Great, I'll pay today.
"""


def _analysis(is_sales_call=True) -> AnalysisResult:
    return AnalysisResult(
        is_sales_call=is_sales_call, summary="Jane bought.", prospect_name="", prospect_company="Buyer Co",
        prospect_email="", outcome="closed_on_call", outcome_evidence="I'll pay today", objections=[],
        primary_objection_category="none", not_closed_reasons=[], next_steps=[],
    )


@pytest.fixture
def rep(session):
    rep = Rep(name="John Smith", google_email="john@acme.com", role="rep", active=True, takes_calls=True)
    session.add(rep)
    session.flush()
    return rep


@pytest.fixture
def analyzed(monkeypatch):
    calls = []

    def fake(metadata, transcript):
        calls.append((metadata, transcript))
        return _analysis(), "fake-model"

    monkeypatch.setattr(ingest, "analyze_call", fake)
    return calls


def test_parse_call_file():
    parsed = parse_call_file(CALL, "America/New_York")
    assert parsed.started_at.isoformat() == "2026-12-14T10:00:00-05:00"
    assert parsed.prospects[0].name == "Jane Buyer" and parsed.prospects[0].email == "jane@buyer.co"
    assert parsed.phone == "+1 (555) 010-2030" and parsed.recording == "https://example.com/rec#t=1"
    assert [s["start"] for s in parsed.segments] == [0, 15, 65]
    assert parsed.segments[1]["text"] == "Happy to. Our quoting is too slow. It takes two days."


def test_parse_without_timestamps():
    text = "date: 2026-12-14 10:00\nrep: John\n---\nJohn: Hi\nJane: Hello\n"
    assert [s["start"] for s in parse_call_file(text, "UTC").segments] == [0, 20]


def test_parse_rejects_missing_header():
    with pytest.raises(CallFileError, match="date"):
        parse_call_file("rep: john@acme.com\n---\nJohn: hi\n", "UTC")


def test_import_analyzes_and_is_idempotent(session, rep, analyzed, tmp_path):
    path = tmp_path / "call.txt"
    path.write_text(CALL, encoding="utf-8")

    call, created = import_call_file(session, path)
    assert created and call.status == CallStatus.ANALYZED
    assert call.rep is rep and call.transcript_source == "import" and call.duration_sec == 1500
    assert [p.email for p in call.external_participants] == ["jane@buyer.co"]
    assert call.analysis.prospect_email == "jane@buyer.co"  # falls back to the header email
    assert call.prospect_phone and call.recording_url.startswith("https://")
    assert "Jane Buyer <jane@buyer.co>" in analyzed[0][0]["Prospect attendees"]
    assert "[01:05] Jane Buyer: Great, I'll pay today." in analyzed[0][1]

    session.flush()
    again, created_again = import_call_file(session, path)
    assert again.id == call.id and not created_again and len(analyzed) == 1


def test_import_without_prospect_is_skipped(session, rep, analyzed, tmp_path):
    path = tmp_path / "standup.txt"
    path.write_text("date: 2026-12-14 09:00\nrep: John Smith\nattendee: Sarah <sarah@acme.com>\n---\nJohn: Standup\n")
    call, _ = import_call_file(session, path)
    assert call.status == CallStatus.SKIPPED and call.status_reason == "no external attendees" and not analyzed


def test_import_unknown_rep(session, rep, tmp_path):
    path = tmp_path / "x.txt"
    path.write_text("date: 2026-12-14 09:00\nrep: nobody@acme.com\nprospect: A <a@b.co>\n---\nA: hi\n")
    with pytest.raises(CallFileError, match="reps.yaml"):
        import_call_file(session, path)
