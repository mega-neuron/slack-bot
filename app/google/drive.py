from pathlib import Path

from googleapiclient.http import MediaIoBaseDownload

from app.google.auth import google_service


def recording_view_url(file_id: str) -> str:
    return f"https://drive.google.com/file/d/{file_id}/view"


def download_file(subject: str, file_id: str, destination: Path) -> Path:
    svc = google_service("drive", "v3", subject)
    request = svc.files().get_media(fileId=file_id, supportsAllDrives=True)
    with destination.open("wb") as fh:
        downloader = MediaIoBaseDownload(fh, request, chunksize=32 * 1024 * 1024)
        done = False
        while not done:
            _, done = downloader.next_chunk()
    return destination
