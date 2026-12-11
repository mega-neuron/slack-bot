from functools import lru_cache
from typing import Any

from google.oauth2 import service_account
from googleapiclient.discovery import build

from app.config import get_settings

SCOPES = [
    "https://www.googleapis.com/auth/meetings.space.readonly",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/drive.readonly",
]


@lru_cache
def _base_credentials() -> service_account.Credentials:
    return service_account.Credentials.from_service_account_file(
        get_settings().google_service_account_file, scopes=SCOPES
    )


def google_service(api: str, version: str, subject: str) -> Any:
    """Build an API client that acts as `subject` via domain-wide delegation."""
    credentials = _base_credentials().with_subject(subject)
    return build(api, version, credentials=credentials, cache_discovery=False)
