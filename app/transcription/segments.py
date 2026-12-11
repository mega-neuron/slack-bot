"""Normalize transcripts from any source into speaker segments: {"speaker", "start", "text"}."""

from datetime import datetime
from typing import Any

from app.google.meet import parse_time


def _append(segments: list[dict], speaker: str, start: float, text: str) -> None:
    text = text.strip()
    if not text:
        return
    if segments and segments[-1]["speaker"] == speaker:
        segments[-1]["text"] += " " + text
    else:
        segments.append({"speaker": speaker, "start": round(max(start, 0.0), 1), "text": text})


def segments_from_meet(
    entries: list[dict[str, Any]], speaker_names: dict[str, str], call_start: datetime
) -> list[dict]:
    """Meet transcript entries -> segments, merging consecutive entries by the same speaker."""
    segments: list[dict] = []
    for entry in sorted(entries, key=lambda e: e.get("startTime", "")):
        started = parse_time(entry.get("startTime")) or call_start
        speaker = speaker_names.get(entry.get("participant", ""), "Unknown speaker")
        _append(segments, speaker, (started - call_start).total_seconds(), entry.get("text", ""))
    return segments


def segments_from_utterances(utterances: list[dict[str, Any]]) -> list[dict]:
    """Diarized utterances ({"speaker": int, "start": float, "transcript": str}) -> segments."""
    segments: list[dict] = []
    for u in utterances:
        _append(segments, f"Speaker {u.get('speaker', '?')}", float(u.get("start", 0)), u.get("transcript", ""))
    return segments


def format_timestamp(seconds: float) -> str:
    seconds = int(seconds)
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


def render_transcript(segments: list[dict]) -> str:
    return "\n".join(f"[{format_timestamp(s['start'])}] {s['speaker']}: {s['text']}" for s in segments)
