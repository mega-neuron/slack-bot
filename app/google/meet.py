"""Google Meet REST API v2: conference records, recordings, transcripts, participants."""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.google.auth import google_service

FILE_GENERATED = "FILE_GENERATED"


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


@dataclass
class ConferenceRecord:
    name: str  # "conferenceRecords/{id}"
    space: str  # "spaces/{id}"
    start_time: datetime
    end_time: datetime | None


@dataclass
class Artifact:
    name: str
    state: str
    file_id: str | None  # Drive file ID (recording) or Docs document ID (transcript)
    export_uri: str | None

    @property
    def ready(self) -> bool:
        return self.state == FILE_GENERATED


def _paginate(request_fn, key: str, **kwargs) -> Iterator[dict[str, Any]]:
    page_token = None
    while True:
        response = request_fn(pageToken=page_token, **kwargs).execute()
        yield from response.get(key, [])
        page_token = response.get("nextPageToken")
        if not page_token:
            return


class MeetClient:
    def __init__(self, subject: str):
        self._svc = google_service("meet", "v2", subject)

    def list_conference_records(self, since: datetime) -> list[ConferenceRecord]:
        since_str = since.strftime("%Y-%m-%dT%H:%M:%SZ")
        records = []
        for item in _paginate(
            self._svc.conferenceRecords().list,
            "conferenceRecords",
            filter=f'start_time>="{since_str}"',
            pageSize=100,
        ):
            records.append(
                ConferenceRecord(
                    name=item["name"],
                    space=item["space"],
                    start_time=parse_time(item["startTime"]),
                    end_time=parse_time(item.get("endTime")),
                )
            )
        return records

    def get_meeting_code(self, space_name: str) -> str | None:
        return self._svc.spaces().get(name=space_name).execute().get("meetingCode")

    def list_recordings(self, record_name: str) -> list[Artifact]:
        return [
            Artifact(
                name=item["name"],
                state=item.get("state", ""),
                file_id=item.get("driveDestination", {}).get("file"),
                export_uri=item.get("driveDestination", {}).get("exportUri"),
            )
            for item in _paginate(
                self._svc.conferenceRecords().recordings().list, "recordings", parent=record_name
            )
        ]

    def list_transcripts(self, record_name: str) -> list[Artifact]:
        return [
            Artifact(
                name=item["name"],
                state=item.get("state", ""),
                file_id=item.get("docsDestination", {}).get("document"),
                export_uri=item.get("docsDestination", {}).get("exportUri"),
            )
            for item in _paginate(
                self._svc.conferenceRecords().transcripts().list, "transcripts", parent=record_name
            )
        ]

    def list_transcript_entries(self, transcript_name: str) -> list[dict[str, Any]]:
        return list(
            _paginate(
                self._svc.conferenceRecords().transcripts().entries().list,
                "transcriptEntries",
                parent=transcript_name,
                pageSize=100,
            )
        )

    def participant_names(self, record_name: str) -> dict[str, str]:
        """Map participant resource name -> display name."""
        names = {}
        for item in _paginate(
            self._svc.conferenceRecords().participants().list, "participants", parent=record_name
        ):
            user = item.get("signedinUser") or item.get("anonymousUser") or item.get("phoneUser") or {}
            names[item["name"]] = user.get("displayName") or "Unknown speaker"
        return names
