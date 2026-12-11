# Slack setup

The app posts the weekly report (Phase 1) and answers questions (Phase 2). It connects through
**Socket Mode**, so it needs no public URL.

## 1. Create the app from a manifest
1. Go to <https://api.slack.com/apps> → **Create New App → From a manifest**, and pick your workspace.
2. Paste this YAML:

```yaml
display_information:
  name: Sales Insights
  description: Weekly sales call reports and answers about sales calls.
  background_color: "#1f2937"
features:
  app_home:
    home_tab_enabled: false
    messages_tab_enabled: true
    messages_tab_read_only_enabled: false
  bot_user:
    display_name: Sales Insights
    always_online: true
oauth_config:
  scopes:
    bot:
      - chat:write
      - users:read
      - users:read.email
      - app_mentions:read
      - im:history
      - im:read
      - im:write
settings:
  event_subscriptions:
    bot_events:
      - app_mention
      - message.im
  interactivity:
    is_enabled: true
  socket_mode_enabled: true
  org_deploy_enabled: false
  token_rotation_enabled: false
```

3. **Install to Workspace**. A workspace admin may need to approve it.

## 2. Collect the values for `.env`
| `.env` key | Where to find it |
|---|---|
| `SLACK_BOT_TOKEN` | **OAuth & Permissions → Bot User OAuth Token** (`xoxb-…`) |
| `SLACK_REPORT_CHANNEL` | Channel ID of e.g. `#sales-weekly` (channel name → *View channel details* → ID at the bottom) |
| `SLACK_OPS_CHANNEL` | Optional channel ID for pipeline failure alerts |
| `SLACK_APP_TOKEN` | **Basic Information → App-Level Tokens → Generate**, scope `connections:write` (`xapp-…`) |
| `SLACK_CALLS_CHANNEL` | Optional channel ID, e.g. `#sales-calls`, where a card is posted for every newly analyzed call |
| `SLACK_REVIEW_CHANNEL` | Optional channel ID, e.g. `#sales-bot-review`, for payment matches to confirm (Phase 3, see [airtable-setup.md](airtable-setup.md)) |

## 3. Invite the bot
In each channel, run `/invite @Sales Insights`.

## 4. Test
```
salesbot report --dry-run   # prints the report to the terminal
salesbot report             # posts it to SLACK_REPORT_CHANNEL
salesbot bot                # starts the question bot; then DM it or @mention it
```

## How people use the question bot
- **@mention it in a channel**, or **DM it**. It always replies in a thread.
- **Follow-up questions in the same thread** keep the context ("why wasn't it closed?"). In channels,
  each follow-up must @mention the bot. In DMs it is not needed.
- **About one call:** reply in that call's card thread (`SLACK_CALLS_CHANNEL`), or mention the call by
  number (`#123`, shown in the weekly report thread and on cards), or paste its recording link.
- Every answer ends with **Sources**: the calls behind it, with date, rep, prospect, outcome and recording link.
