# Airtable payment check (Phase 3)

Once Airtable is connected, a deal counts as **closed only when a payment in Airtable is matched to
the call**. This drives the weekly report's closed deals and close rate, and every answer the
question bot gives. The AI's own judgement of the call ("closed on call", "lost", …) is still
stored and shown next to the payment status, so disagreements are visible.

## Setup

1. **Create a personal access token** at <https://airtable.com/create/tokens>:
   - Scopes: `data.records:read` (add `schema.bases:read` if you want to browse fields)
   - Access: only the base that holds payments
2. **Add to `.env`:**
   ```
   AIRTABLE_TOKEN=pat...
   AIRTABLE_BASE_ID=app...        # from the base URL: airtable.com/appXXXX/tblYYYY/...
   AIRTABLE_TABLE=Payments        # table name or tbl... ID
   AIRTABLE_VIEW=                 # optional: read only this view, e.g. "Paid"
   AIRTABLE_FILTER_FORMULA=       # optional, e.g. {Status}='Paid'
   ```
3. **Map your column names** (defaults shown):
   ```
   AIRTABLE_EMAIL_FIELD=Email
   AIRTABLE_PHONE_FIELD=Phone
   AIRTABLE_NAME_FIELD=Name
   AIRTABLE_DATE_FIELD=Payment Date   # if empty on a record, the record's created time is used
   AIRTABLE_AMOUNT_FIELD=Amount
   AIRTABLE_PRODUCT_FIELD=            # optional
   ```
   Lookup and linked fields work; the first value is used.
4. **Check the mapping:** `salesbot check-airtable` prints your table's field names and how the
   first records are read. Fix any field setting that shows `None` where you expected a value.
5. **First sync:** `salesbot airtable-sync`, then `salesbot review` to see anything that needs a decision.
6. **Optional, the Slack review channel:** create e.g. `#sales-bot-review`, invite the bot and set
   `SLACK_REVIEW_CHANNEL` to its channel ID. Review items are posted there with buttons.

The sync then runs every hour (`AIRTABLE_SYNC_INTERVAL_MINUTES`), and once more right before the
Saturday report. Refunds or deleted records disappear from the mirror on the next sync.

## How a call is matched to the person in Airtable

**Who the prospect is.** For each call the bot knows:
- the emails of external attendees on the **Google Calendar invite** (the most reliable source)
- any email the prospect **said on the call**
- a phone number found in the **invite description** (booking forms such as Calendly put it there)
- the prospect's **name**, from the invite and from the call analysis

**Which payments are considered.** For each payment, the bot looks at calls held up to
`ATTRIBUTION_WINDOW_DAYS` (default 30) **before** the payment date. Calls later on the same day as
the payment also count, because Airtable dates often have no time.

**How they're compared.** Normalization happens first:
- Emails are lowercased, `+tags` are removed, and dots are ignored in Gmail addresses (`J.Doe+x@gmail.com` = `jdoe@gmail.com`).
- Phones are compared on their last 10 digits (`+1 (555) 010-2030` = `555.010.2030`).
- Names are compared ignoring case, accents, punctuation and word order.

| # | Rule | Result |
|---|---|---|
| 1 | Payer email = a prospect email | **Closed** automatically |
| 2 | Payer phone = the phone on the invite | **Closed** automatically |
| 3 | Same company email domain *and* near-identical name (≥ 90%). Personal domains like gmail.com don't count as a company. | **Needs review** |
| 4 | Near-identical name only | **Needs review**; never counted automatically |

The strongest rule wins. If several calls match equally well, the **most recent call before the
payment** gets the deal, so the rep who had the last conversation is credited. Earlier calls with
the same prospect show as *"Paid after a later call"*. They're not counted as closed, so one
payment is never counted twice.

## Calls where no match is found

Every call ends up with exactly one status:

| Status | Meaning | In the close rate? |
|---|---|---|
| **Paid** | A payment is matched (automatically or confirmed by a manager) | Counts as closed |
| **Payment match in review** | An uncertain (name-based) match is waiting for a manager | Not closed until confirmed |
| **No payment yet** | Prospect is identifiable; no payment so far, still inside the 30-day window. Rechecked every sync. | Counts as not closed (the report notes how many are still in the window) |
| **No purchase** | The window passed without a payment | Not closed |
| **Paid after a later call** | The prospect paid, but the deal was credited to a later call | Not closed (credited to the later call) |
| **Prospect not identifiable** | No external email or phone on the call (e.g. someone joined by link without an invite) | **Excluded**, because it can't be checked. The report says how many. |

**The review queue.** `salesbot review` lists open items. They're also posted to
`SLACK_REVIEW_CHANNEL` when that's set:

- **Possible match**: **Confirm** or **Not this call**. A rejected pairing is never proposed again,
  and the payment may then be matched to a different call.
- **Can't check this call**: **Link a payment** (enter the Airtable record ID `rec…` or the payer's
  email) or **No purchase / dismiss**.
- **AI says closed, but no payment**: raised `DISCREPANCY_AFTER_DAYS` (default 7) after the call.
  Often the payer used a different email. **Link a payment** fixes it.
- **Paid, but the AI said lost**: a check that the match is right. **Match is right** or **Wrong match**.

Items resolve themselves when the situation changes, for example when the payment arrives. If any
manager is configured in `reps.yaml` (`role: manager`), only managers can press the buttons.

From the terminal:
```
salesbot review                         # open items
salesbot resolve 12 confirm             # confirm | reject | dismiss
salesbot link 345 jane@payer.com        # attribute a payment to call #345 (or use recXXXX)
```

## Payments with no call

A payment that matches no call in the window is kept but not attributed. Examples are a purchase
without a sales call, or a payer whose email and name differ from the call. `salesbot airtable-sync`
reports the count (`payments_without_call`). Link one by hand with `salesbot link` if it belongs to a call.
