from datetime import UTC, datetime

from app.transcription.segments import (
    format_timestamp,
    render_transcript,
    segments_from_meet,
    segments_from_utterances,
)

START = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)


def test_meet_entries_merge_consecutive_speaker_turns_and_use_offsets():
    entries = [
        {"participant": "p/1", "text": "Hi there.", "startTime": "2026-12-01T15:00:05Z"},
        {"participant": "p/1", "text": "Thanks for joining.", "startTime": "2026-12-01T15:00:08Z"},
        {"participant": "p/2", "text": "Happy to be here.", "startTime": "2026-12-01T15:01:10Z"},
        {"participant": "p/2", "text": "  ", "startTime": "2026-12-01T15:01:12Z"},
    ]
    segments = segments_from_meet(entries, {"p/1": "John", "p/2": "Buyer"}, START)
    assert segments == [
        {"speaker": "John", "start": 5.0, "text": "Hi there. Thanks for joining."},
        {"speaker": "Buyer", "start": 70.0, "text": "Happy to be here."},
    ]


def test_unknown_participant_gets_placeholder_name():
    segments = segments_from_meet([{"participant": "p/9", "text": "Hello", "startTime": "2026-12-01T15:00:00Z"}], {}, START)
    assert segments[0]["speaker"] == "Unknown speaker"


def test_utterances_to_segments():
    segments = segments_from_utterances(
        [
            {"speaker": 0, "start": 1.2, "transcript": "Hello."},
            {"speaker": 1, "start": 3.0, "transcript": "Hi."},
            {"speaker": 1, "start": 4.0, "transcript": "How much is it?"},
        ]
    )
    assert [s["speaker"] for s in segments] == ["Speaker 0", "Speaker 1"]
    assert segments[1]["text"] == "Hi. How much is it?"


def test_render_and_timestamps():
    assert format_timestamp(75) == "01:15"
    assert format_timestamp(3725) == "1:02:05"
    text = render_transcript([{"speaker": "John", "start": 75, "text": "Pricing is $500."}])
    assert text == "[01:15] John: Pricing is $500."
