"""Fallback transcription for calls where Meet produced a recording but no transcript."""

from pathlib import Path

import httpx

from app.config import get_settings
from app.transcription.segments import segments_from_utterances

DEEPGRAM_URL = "https://api.deepgram.com/v1/listen"


class TranscriptionError(RuntimeError):
    pass


def transcribe_file(path: Path, content_type: str = "video/mp4") -> list[dict]:
    settings = get_settings()
    if settings.deepgram_api_key is None:
        raise TranscriptionError("DEEPGRAM_API_KEY is not set")

    params = {
        "model": settings.deepgram_model,
        "diarize": "true",
        "utterances": "true",
        "punctuate": "true",
        "smart_format": "true",
    }
    headers = {
        "Authorization": f"Token {settings.deepgram_api_key.get_secret_value()}",
        "Content-Type": content_type,
    }
    def chunks():
        with path.open("rb") as fh:
            while chunk := fh.read(1024 * 1024):
                yield chunk

    response = httpx.post(DEEPGRAM_URL, params=params, headers=headers, content=chunks(), timeout=1800)
    if response.status_code != 200:
        raise TranscriptionError(f"Deepgram returned {response.status_code}: {response.text[:500]}")

    utterances = response.json().get("results", {}).get("utterances", [])
    if not utterances:
        raise TranscriptionError("Deepgram returned no speech")
    return segments_from_utterances(utterances)
