# Google Workspace setup

The bot reads each rep's Meet conference records, transcripts and recordings, plus the matching
Calendar event (for prospect emails). It does this with a **service account using domain-wide
delegation**, which acts as each rep in read-only mode.

You need a **Google Workspace super admin** for steps 4–5.

## 1. Check your Workspace edition
Meet recording and transcripts require Business Standard, Business Plus, Enterprise, or an
equivalent edition. Business Starter cannot record.

## 2. Turn on recording and transcripts
Admin console → **Apps → Google Workspace → Google Meet → Meet video settings**:
- **Recording**: on for the sales reps' organizational unit or group.
- **Transcripts**: on.

Then each rep should turn on **auto-recording and auto-transcripts** for their sales meetings.
Google Calendar → event → Meet video settings → Meeting records → "Record meeting automatically"
and "Transcribe meeting automatically". If the admin console allows it, set this as the default
for the organizational unit.

> Calls without a Meet transcript can still be processed from the recording if you enable the
> Deepgram fallback (`TRANSCRIPTION_PROVIDER=deepgram`).

## 3. Create the GCP project and service account
1. Go to <https://console.cloud.google.com/> and create a project, e.g. `sales-call-bot`.
2. **APIs & Services → Library**. Enable:
   - Google Meet REST API
   - Google Calendar API
   - Google Drive API
3. **IAM & Admin → Service accounts → Create service account**, e.g. `sales-call-bot`. No roles needed.
4. Open the service account → **Keys → Add key → JSON**. Save the file as `secrets/google-sa.json`
   in this project. Never commit it; `.gitignore` already excludes `secrets/`.
5. Copy the service account's **Client ID**, a long number shown on its details page.

> If your organization blocks service-account key creation (policy
> `iam.disableServiceAccountKeyCreation`), an admin must allow it for this project.

## 4. Grant domain-wide delegation
Admin console → **Security → Access and data control → API controls → Manage domain-wide
delegation → Add new**:
- **Client ID**: the number from step 3.5
- **OAuth scopes** (comma-separated, exactly):
  ```
  https://www.googleapis.com/auth/meetings.space.readonly,https://www.googleapis.com/auth/calendar.readonly,https://www.googleapis.com/auth/drive.readonly
  ```

Changes can take a few minutes, and occasionally up to 24 hours, to take effect.

## 5. Verify
After filling in `.env` and `reps.yaml`:
```
salesbot check-google john@yourcompany.com
```
You should see the rep's Meet conferences from the last 7 days and "Calendar: OK".

Common errors:
- `unauthorized_client`: delegation isn't set up, the client ID is wrong, or the scopes don't match exactly.
- `403 ... API has not been used in project`: enable the API from step 3.2.
- Zero conferences: the Meet API only lists meetings **organized by** that user, and only from the last 30 days.

## Limits worth knowing
- **30-day window.** Google deletes Meet conference records 30 days after the meeting ends, so
  `salesbot backfill` reaches back at most 30 days. Older calls would need a separate import
  from the reps' Drive "Meet Recordings" folders; this is not built yet.
- **Organizer only.** A call is found through the rep who *organized* it. If prospects book via
  a scheduling tool, make sure the rep's calendar is the organizer.
