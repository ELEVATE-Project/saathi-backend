# Release 1.5.0 — MIP Tracking Schema

**Service:** saathi-backend

> ⚠️ **Back up the database before deploying.** This release runs migrations
> `0105`–`0115`. They create the MIP tables, add one column to `chatbot_companychat`
> (`0109`) and run two data backfills on the new MIP table (`0111`, `0114`).

---

## Table of Contents

- [What's New](#whats-new)
- [Data Model](#data-model)
- [Migrations](#migrations)
- [Dependencies](#dependencies)
- [Deployment](#deployment)
- [Bot setup scripts](#bot-setup-scripts)
- [References](#references)

---

## What's New

- **MIP tracking**: four new tables (`Mip`, `MipDetails`, `MipStory`,
  `MipCheckInRule`) store each user's MIP (the improvement plan Saathi
  generates), its status, its story report and its check-in rules.
- **MIP saved on plan creation**: when the download of a complete plan starts, the MIP
  is saved before its PDF and DOCX are rendered, so a failed render (e.g. Gotenberg down)
  never stops it.
  - Only a complete plan is saved. The rendered files are added to the MIP; a file that
    failed shows as "not generated" in admin until a later download of the plan renders it.
    When no file renders, the user sees "Download is not available right now. Please try
    again later."
  - A chat holds one MIP by default. The bot's `CompanyBot.other_params.mip.max_per_chat`
    sets the limit; a bot without it uses the env var `MIP_DEFAULT_MAX_PER_CHAT`
    (1 when unset).
  - Saathi then asks for the start date. The question has no chips; the user types the date.
- **MIP start date from chat**: the Saathi bot saves the date the user types with its new
  tool `set_mip_start_date`, then confirms it ("Got it! Your [MIP title] MIP starts
  9 December 2026. I'll check in with you from here."). The MIP moves to started, its
  planned end date and next check-in are set, and the chat's sidebar tag changes to
  In progress. After two replies with no usable date, the MIP's creation date is used.
  Every reply in a chat with a MIP gets the MIP's saved facts in the bot's prompt.
- **MIP edits**: until the MIP's end date is given, the user can change the saved plan in its
  chat (merge, remove or reword steps, change the objective, indicators or length). The goal
  can't be changed. Once they confirm, Saathi sends new PDF/DOCX files ("Your plan is updated
  and ready to download.") and saves the changes to the same MIP, so the MIP always holds
  the latest confirmed version (a confirmed earlier version too). The edit is saved before
  the new files are rendered and replaces the old plan's files. Unchanged steps keep their
  progress, and a new length moves the planned end date and the next check-in. The bot
  never tells the user check-in dates or how often it checks in.
- **MIP completion**: when the user says the MIP is complete, Saathi congratulates them,
  records that day (new tool `claim_mip_completion`) and asks the completion day (the start
  date first if it was never given). An approximate day is fine, and a day given with the
  news isn't asked for again. Saathi always confirms the day before saving it with
  `complete_mip`, because it can't be changed later. "Don't remember" or "not now" proposes
  the day the user said it was complete. The MIP becomes completed, its tag shows Completed,
  and its plan, start date and steps can no longer change. Every tracking check-in stops;
  only the report check-ins remain. Until the day is given, the completion date is asked
  daily from the next day.
- **MIP closed (difficulties)**: when the user says they can't complete the MIP, Saathi
  asks what got in the way, saves it (`close_mip`, `Mip.closure_notes`) and closes the MIP:
  no more check-ins and no tag. A user who is only struggling gets help, and the MIP stays
  open. A closed MIP can still be completed later.
- **MIP step progress**: "I finished step 2" marks that action step done (`update_mip_progress`);
  only the step's status changes. When every step is done, Saathi asks whether the MIP is complete.
- **MIP check-ins when a chat opens**: when the user opens a chat whose MIP has a
  check-in due, Saathi sends it in the chat language with the rule's chips and saves it
  in the chat. The engine then schedules the next check-in. Each MIP is asked at most
  once a day, and never while the chat is mid-conversation (latest message under 5 minutes old).
  Report check-ins (`REPORT_REMINDER`, `REPORT_CONTINUE`) are not sent while
  `MIP_SEND_STORY_CHECK_INS` is off.
  - **Delivery:** over the WebSocket. The WebSocket `authenticate` of an existing chat queues the
    Celery task `mip_tasks.send_due_mip_messages`, which sends the check-in, then a top-level frame
    `{"source": "system", "error": false, "event": "mip_check_ins_done", "count": n}` (also when it
    sent nothing or failed). The user's first message on that socket waits for the task (at most 20 s).
  - **History API:** the frontend asks `GET /api/companychat/?session=<id>&mip_check_ins=socket`. The
    API then writes nothing and adds `mip_check_in_due` (bool) and `latest_message_id` to the response;
    when a check-in is due the frontend opens the socket to receive it. Without the parameter (older
    frontends) the API writes the due check-in before it returns the history, as before.
  - **History pages:** a load with only `?session=` (no `limit`, no `offset`) returns the chat's newest 100
    messages, oldest first, with and without `mip_check_ins=socket`. Before, the current frontend's request got
    the oldest 100, so a new report card was missing in a longer chat. `previous` links to exactly the messages
    before the page, so paging back repeats none. Requests with a `limit` or an `offset` return the same
    messages as before. The frontend shows only the page it loads: older messages stay saved but aren't shown.
  - **Second tab or reload while it is being written:** a check-in claimed in the last 25 s and not saved
    yet still makes `mip_check_in_due` true. That client's task claims nothing, waits for the message
    and counts it in its done frame; the frontend then loads it from the history API.
  - **Logs and limits:** each task logs `[mip] check-in task chat <id>: queue wait X s, ran Y s, saved N`
    (a warning when the queue wait is over 5 s). A task that waited over 20 s in the queue sends nothing
    and leaves the check-in due for the next opening. No retries. Deploy the backend web and Celery
    workers from the same release: the done frame needs the new consumer handler.
- **Bot configuration in code**: the five Saathi bots (title, MIP summary,
  MIP check-in writer, profile, saathi) are now set up from `chatbot/scripts/bot_setup/`, one script
  per bot, covering prompt, tools, settings, languages, voices, vernaculars,
  flows, the 8 MIP check-in rules and the MIP media templates. The same command
  sets up a fresh database or updates an existing one; it is a dry run unless
  you pass `--apply`. See [Bot setup scripts](#bot-setup-scripts).
- **New MIP summary bot**: `/saathi-mip-summary`, linked to the `saathi` flow as
  its `story_bot`.
- **New MIP check-in writer bot**: `/saathi-mip-check-in` writes the text of each
  MIP check-in message. The Saathi bot names it by route in
  `other_params.mip.check_in_bot_route`; without it, check-ins are sent with the
  rule's template wording. The completion-date question (`ASK_END_DATE`) is asked only
  while no completion date is saved. If its template can't be used (for example it names
  `{end_date}`), a date-free question is sent instead. It counts as asked only once its
  message is saved; otherwise it is asked again at the next chat opening.
- **MIP tag in the chat sidebar**: GET `/api/chatsession/` (list and detail) returns
  `mip_tag` for each chat: `GENERATED`, `IN_PROGRESS` (started or paused), `COMPLETED`,
  `STORY_GENERATED`, or `null` (no MIP, or a closed one). It is worked out from the chat's
  latest MIP and its story on each request (`chatbot/services/mip/indicator.py`); nothing is
  stored on the chat. The plan-download message's `extra_content.mip_indicator` is now
  `{session, tag}` (was `{session, show}`), and the replies that save a start date, complete
  a MIP or close it carry it too, so the open page updates the tag live.
  The frontend reads both.
- **Open the celebratory report**: `POST /api/mip/<mip_id>/story/open/` (headers `X-auth-token` and
  `X-refresh-token`, no body; `chatbot/services/mip/story_open.py`). Called when the user taps the Mitra link in chat. It makes
  the user's Mitra session the first time (summary bot, then Mitra's POST) and reuses it after that, and
  answers `200 {"url"}`: a fresh Mitra login URL
  `<MITRA_FE_BASE_URL>/sso-mitra?flow=<MITRA_FLOW_ROUTE>&accToken=&refToken=&preferred_language=&sessionId=`
  that holds the user's login tokens, so it is never stored or logged. `refToken` comes from the
  `X-refresh-token` header; without it the URL is still built, with `refToken` empty. `preferred_language` is the
  language stored with the Mitra session. Errors are `{"code", "error"}`: 404 `MIP_NOT_FOUND` (no such MIP, or not the caller's), 409
  `MIP_NOT_COMPLETED`, 409 `STORY_NOT_AVAILABLE` (report switched off for the company, or a generated report
  with no Mitra session to reopen), 503
  `MITRA_UNAVAILABLE` (Mitra failed, timed out or isn't configured; nothing is saved, the user can retry).
  Responses are sent with `Cache-Control: no-store` and `Referrer-Policy: no-referrer`. The MIP's row stays
  locked while the summary (up to 30 s) and the PUT run, so a double tap makes one session.
- **Celebratory report in the chat** (`chatbot/services/mip/story_chat.py`):
  - **Offer at completion:** the reply that saves the completion date ends with "Would you like to … create a
    celebratory report …?" and the chips Share now / Later. The backend adds this question itself, below the
    model's congratulation, and it is translated with the reply. It counts as the first `REPORT_REMINDER`: the saved
    row has `extra_content.check_in`, but the live frame doesn't, so the frontend handles it as a normal reply.
    The next reminder is due a week later, even when another check-in went out that day. It is offered only while
    `MIP_SEND_STORY_CHECK_INS` and the report switch are on and the MIP has no story yet. If the reply isn't saved,
    nothing is counted and the reminder comes at the next chat opening. An error reply or a streamed reply gets no
    offer.
  - **New Saathi bot tool `start_mip_story`:** "Share now", "Continue", "create my report" or "Make changes" give a
    reply with `extra_content.redirect = {mip_id, provider: "MITRA", action}` (+ `mip_ids`). The frontend shows it as
    a "celebratory report" link (inside the message bubble), which calls the open-story endpoint above. `action` is `START` (no story, or
    declined), `CONTINUE` (in progress) or `EDIT` (generated, after the user says yes to "make changes?"). It never
    calls Mitra and never changes the story, except on decline.
  - **Decline:** a clear refusal stores a `DECLINED` story (no provider when it was never opened) and the report
    reminders stop. The user can still ask for the report later. A generated report is never declined.
  - **Prompt:** every report rule is in one section of the Saathi prompt, between `<!-- CELEBRATORY REPORT (MITRA):
    START … -->` and `<!-- … END -->`. "Later" or a bare "No" gets a short reply with no tool.
- **Report kept up to date from Mitra** (`chatbot/services/mip/story_sync.py`). Mitra never calls Saathi, so
  Saathi reads the user's Mitra session (Mitra's `GET`, with the user's own login token) whenever the user loads a
  chat's history: `GET /api/companychat/?session=…`, first page, the caller's own chat, both with and without
  `mip_check_ins=socket`. The sync runs before the page and the check-in answer are read, so:
  - A finished report (`story.stage` COMPLETED) makes the `MipStory` `GENERATED` with its text and files,
    and the report reminders stop (`mip_check_in_due` is false in that same answer).
  - Once the report has a PDF, one report card is posted in the chat: a bot message with
    `extra_content.download {pdf_url, docx_url?, file_name}`, `mip_ids`, `mip_report {mip_id}` and `mip_indicator`.
    It is on the page a plain load returns (the newest messages, however long the chat is), and
    `latest_message_id` points at it.
  - `file_name` is "<plan title> - celebratory report", translated into the report's language like the card's message
    (English if the translation fails). It is set when the card is first posted and kept afterwards.
  - An edit in Mitra (a newer `story.updated_at`, or a new PDF) replaces the saved text and files, and one
    "report updated" message follows the card, even when Mitra keeps the same PDF link; new links also update the card
    in place. The report link keeps the language the session was created with, not the one Mitra returns.
  - Asking in the chat to download the finished report posts its files again below the reply
    (`start_mip_story` with `download: true`, `extra_content.mip_report_download`).
  - Only COMPLETED MIPs whose story has a Mitra session, and only while the company's report switch is on. A chat
    without one costs two small database queries (ownership and the MIP lookup) and no Mitra call.
  - Not while the chat's newest message is under 5 s old: that load is the frontend's reload right after a reply,
    which takes the newest bot row for the reply, so a card posted then would be mistaken for it. A return from
    Mitra always comes later, so it syncs.
  - A report card posted on a chat open makes the chat "not quiet" for that open, so another MIP's due check-in in
    the same chat (only with more than one MIP per chat) comes at the next open after 5 minutes.
  - At most one Mitra call per MIP every 10 s (the frontend reloads the history after each reply), and a 2 s Mitra
    timeout on this path (`MITRA_TIMEOUT_SECONDS` still applies to opening the report). A slow or failing Mitra,
    or a cache error, changes nothing and never stops the history from loading; the next load tries again.
  - Nothing in Celery or on the WebSocket calls Mitra, and the token is never stored or logged.
  - **Logs and alert** (`mitra_client.py`). Every call that reaches Mitra writes one line to the `django` logger:
    `[mitra] get_session mip=<id> session=<id> status=<code> ms=<n> ok` (INFO), or `... failed <error class> (<Mitra's
    message>)` (WARNING; `status=-` when Mitra didn't answer). Search `error.log` / `/log-viewer/` for `[mitra]`.
    Failed calls are counted in the cache (key `mitra:failures`, fixed 10-minute window). The 5th failure in a window
    writes one `[mitra] ALERT` line at ERROR, which also goes to Sentry where `SENTRY_DSN` is set. 403 and 404 are one
    user's session and are not counted. The numbers are constants in `constants.py` (`MITRA_FAILURE_*`). Every
    report change in `MipStory` has a history reason (`MIP_HISTORY_REASON_STORY_*`).
  - No response shape changes: the page can just hold the new card or "updated" message.
- **Report status messages and wording** (`story_sync.py`, `mip_check_in_rules.py`). Before the report card exists,
  the same sync posts a plain bot message when the state changes, once per state (a newer one of the same MIP is
  not repeated; nothing is written to `MipStory`, so the "continue" reminder clock is not restarted). They are
  translated into the chat language, and carry `extra_content {mip_ids, mip_report_status {mip_id, line}}` with
  `line` `ANSWERS_SAVED` or `BEING_PREPARED`. While a report is `BEING_PREPARED`, the open chat asks for its history
  again up to 3 times in about 1 minute (at least 12 s apart), so the card appears without a reload:
  - "Your answers are saved. You can continue your celebratory report for your improvement plan whenever you like."
    when Mitra's `session_status` is IN_PROGRESS, PAUSED or RESUME and the story isn't final. Nothing for STARTED
    or a null status.
  - "Thank you for sharing your improvement journey! Your celebratory report for your improvement plan is
    being prepared. It will appear here in this chat once it's ready." when Mitra's chat is COMPLETED but the story isn't
    final, or the story is final but has no PDF yet. The report card follows once the PDF arrives.
  - A status line makes the chat "not quiet" for that open (as the card does), so a due check-in comes at the next
    open after 5 minutes.
  - **Check-in wording:** `REPORT_REMINDER` and `REPORT_CONTINUE` say "your improvement plan" or "your journey"
    (catalogue §12, §16), as do all the report messages in the chat (`constants/messages.py`) and the Saathi prompt's
    "Later" replies; only the download file name keeps the title. Chips and the weekly cadence are unchanged. The check-in writer bot's notes for the repeat reminder follow the
    catalogue's §13 shape. The Saathi prompt has one more bullet in the report section: if the user asks about the
    report while it is being prepared, the reply says so, with no tool.
  - **Data to sync** (dry run first; each prints only these differences): `sync_saathi_bot.py` (two rule texts, the
    prompt bullet and the "Later" replies) and `sync_saathi_mip_check_in_bot.py` (the writer notes). Pass the same `--provider` the
    environment already uses: the scripts' default (`openrouter`) differs from a database set to `anthropic`, and
    the dry run shows it as a gateway provider/model change.
  - **QA note (cadence):** in Django admin, *MIP check-in rules*, `REPORT_REMINDER` / `REPORT_CONTINUE` can be set to
    `EVERY_N_DAYS` (e.g. 1, 2 or 3) or `DAY_OFFSETS` `[1, 2, 9, 16]` with `max_asks` 4 (the catalogue's cadence),
    with no code change. At most one ask per MIP per day. An edit applies from the next date the engine works out,
    so for an existing MIP set its `next_check_in_on` to today. The next `sync_saathi_bot.py --apply` puts the
    weekly setting back.
- No other API changes. Admin: the MIP page shows the new start-date attempts, completion and
  closure fields. Changing a MIP's status, tracking-declined flag or dates there recalculates
  its next check-in (a paused, closed or declined MIP gets none), unless the same save sets
  the next check-in by hand. A due check-in is never sent to a MIP that no longer takes it.
  Celery: the new task `mip_tasks.send_due_mip_messages` above.

---

## Data Model

<details markdown="1">
<summary>New tables</summary>

| Model | Table | Holds | Relations |
|---|---|---|---|
| `MipCheckInRule` | `chatbot_mipcheckinrule` | Check-in question config: trigger, schedule, message, chips | `flow` → `Flow` |
| `Mip` | `chatbot_mip` | One row per generated MIP: owner, chat, status, dates, next check-in | `profile`, `chat_session`, `next_check_in_rule` |
| `MipDetails` | `chatbot_mipdetails` | Plan content: goal, objective, duration, action steps, files | 1:1 `mip` |
| `MipStory` | `chatbot_mipstory` | Story report from an external provider (Mitra) | 1:1 `mip` |

Foreign keys to existing tables are `PROTECT`: once MIP rows exist, the linked
`Flow`, `Profile` or `ChatSession` can't be deleted.

Source: [`chatbot/models/mip_models.py`](../../../../chatbot/models/mip_models.py)

</details>

<details markdown="1">
<summary>Constraints & indexes</summary>

| Table | Rule |
|---|---|
| `chatbot_mipcheckinrule` | Unique (`flow`, `code`). Only the parameter for `schedule_type` is set. |
| `chatbot_mip` | `STARTED` needs `start_date`. `end_date` is set only when `COMPLETED`. `next_check_in_rule` and `next_check_in_on` are both set or both empty. |
| `chatbot_mipdetails` | `duration_days > 0`. `files` has `pdf` and `docx`. |
| `chatbot_mipstory` | `GENERATED` needs `files.pdf` and `generated_at`. A session ID needs a provider. Unique (`provider`, `external_session_id`). |

Indexes on `chatbot_mip`: (`user_id`, `status`), and a partial index on
`next_check_in_on` for rows with a check-in due.

</details>

<details markdown="1">
<summary>Enums</summary>

| Enum | Values |
|---|---|
| `MipStatus` | `GENERATED`, `STARTED`, `PAUSED`, `COMPLETED`, `CLOSED` |
| `MipStoryStatus` | `DECLINED`, `IN_PROGRESS`, `GENERATED` |
| `MipStoryProvider` | `MITRA` |
| `MipCheckInTrigger` | `MIP_CREATED`, `START_DATE_SET`, `TIMELINE_ENDED`, `COMPLETION_CLAIMED`, `MIP_COMPLETED`, `STORY_LEFT` |
| `MipCheckInSchedule` | `DAY_OFFSETS`, `EVERY_N_DAYS`, `PERCENT_OF_TIMELINE` |

Source: [`chatbot/models/enums.py`](../../../../chatbot/models/enums.py)

</details>

---

## Migrations

<details markdown="1">
<summary>0105–0108</summary>

| Migration | Creates |
|---|---|
| `0105_mip_check_in_rule` | `chatbot_mipcheckinrule` + history |
| `0106_mip` | `chatbot_mip` + history |
| `0107_mip_details` | `chatbot_mipdetails` + history |
| `0108_mip_story` | `chatbot_mipstory` + history |

All four are `CreateModel` only: no data migration, no change to existing
tables. Source: [`chatbot/migrations/`](../../../../chatbot/migrations/)

</details>

<details markdown="1">
<summary>0109–0111</summary>

| Migration | Changes |
|---|---|
| `0109_companychat_bot_history_id` | `chatbot_companychat` (existing table): adds `bot_history_id` |
| `0110_mip_company` | `chatbot_mip` + history: adds `company` |
| `0111_mip_company_backfill` | data: fills `company` on existing MIP rows |

</details>

<details markdown="1">
<summary>0112</summary>

| Migration | Changes |
|---|---|
| `0112_mip_tracking_fields` | `chatbot_mip` + history: adds `start_date_invalid_attempts` (default 0), `completion_reported_on` and `closure_notes` (nullable) |

Additive only: no data migration. Rollback: `migrate chatbot 0111_mip_company_backfill`
(drops the three columns and their values).

</details>

<details markdown="1">
<summary>0113–0115</summary>

| Migration | Changes |
|---|---|
| `0113_mip_completion_invalid_attempts` | `chatbot_mip` + history: adds `completion_invalid_attempts` |
| `0114_mip_help_note_backfill` | data: marks the help note as shown on MIPs that already have a start date |
| `0115_mipstory_generated_summary` | `chatbot_mipstory` + history: adds `generated_summary` |

</details>

---

## Dependencies

- **Python packages**: none added (`pyproject.toml` and `uv.lock` unchanged).
- **Django**: `>=5.1` for `CheckConstraint(condition=...)`; `uv.lock` pins 5.2.
- **PostgreSQL**: required for the JSON key constraints (`has_key` / `has_keys`).
- **Env vars**: eleven new (two for MIPs, eight for Mitra, one for the Saathi frontend's address).
  - `MIP_SEND_STORY_CHECK_INS`: decides whether the report offer and the report check-ins are
    sent. Set `true` wherever the celebratory report should work (dev and QA). `sample.env`
    has `false`, and missing or empty also means false. Production's value is the team's
    call at release time.
  - `MIP_DEFAULT_MAX_PER_CHAT=1` (default, as in `sample.env`). It is
  the MIP limit per chat for a bot whose `other_params.mip` sets no `max_per_chat`. Add
  it to the backend's environment config before deploying
  ([pre-deploy step 3](#pre-deploy-checklist)); when it is missing or empty the backend also uses 1.
  The value is converted to a number and is never less than 1 (0 or a negative value
  means 1). A value that is not a whole number stops the backend and celery at startup
  (`ValueError`).
  - `MITRA_*`: how Saathi reaches Mitra, which writes the celebratory report
    (`chatbot/services/mip/mitra_client.py`). Values differ per environment and come from the
    Mitra team; they are not kept in this repo. Add them to the backend's environment config.
    - `MITRA_API_BASE_URL`: Mitra API host.
    - `MITRA_FE_BASE_URL`: Mitra web app host (where the user is sent).
    - `MITRA_FLOW_ROUTE`: the Mitra flow that writes the report; also sent as `flow` in the report link.
    - `MITRA_REFERENCE_FROM`: the `reference_from` value Mitra gave Saathi; sent when a session is created.
    - `MITRA_CREATE_SESSION_API_PATH`: optional; empty means `/api/external/create-chat-session/` (the POST that creates a session).
    - `MITRA_SESSION_API_PATH`: optional; empty means `/api/external/chat-session/` (the GET `<path><session>/` that reads a session).
    - `MITRA_FE_LOGIN_PATH`: optional; empty means `/sso-mitra`. An older value such as `/login` must be removed or
      changed: the link no longer carries `sso=` and Mitra's new page is `/sso-mitra`.
    - `MITRA_TOKEN_HEADER`: optional; empty means `x-auth-token` (the header that carries the user's token on Mitra's
      API calls).
    - `MITRA_TIMEOUT_SECONDS`: optional; seconds to wait for Mitra; empty, not a number, or outside
      1 to 300 means 10. Keep it at 20 or less: the user waits for the summary and the PUT in one
      request, and proxies in front of the backend often cut a request at 60 s.
  - `SAATHI_FE_BASE_URL`: the default Saathi frontend address (e.g. `https://saathi.example.org`). Mitra sends the
    user back to `<address>/common-chat/<session>`. Several frontend domains can share this backend, so the address is
    the domain the user is on (the request's `Origin`) when it is in `CORS_ALLOWED_ORIGINS`, and this default otherwise.
    With neither, the report can't be opened (503). Mitra gets the address when its session is created, so a report
    opened again from another domain still returns to the first one.
- **Report switch (per company, no deploy)**: `CompanyBot.other_params.mip.story_provider`.
  `MITRA` (any case) means the report is on for that company; empty or missing means off. A value
  that is not a provider also means off, with a warning in the log. Change it in Django admin
  (Company bots → the bot → `other_params`). When it is off, the report check-ins of that
  company are held back (they stay due and are sent once it is back on). The open-story endpoint
  reads the same switch (`common.get_story_provider`; off: 409 `STORY_NOT_AVAILABLE`), and so do the
  report offer at completion and `start_mip_story` (off: no offer and no link; a decline still works), and the
  report sync when a chat loads (off: Mitra isn't called). The report check-ins are sent only when both this
  and `MIP_SEND_STORY_CHECK_INS` are on. **`sync_saathi_bot` sets it back to `MITRA` on every run**,
  so switch it off again after a sync.
- **Redis cache**: the report sync's throttle uses the existing Django cache (`CACHES`, Redis database 1); no
  new setting.
- **Secrets, services, systemd units**: unchanged.

---

## Deployment

### Pre-deploy checklist

1.  **Confirm the database is at `0104_media_template`** (on the backend host):

    ```bash
    cd /opt/deployment/backend/saathi-service/saathi-backend-service
    uv run --frozen python manage.py showmigrations chatbot | tail -1
    # [X] 0104_media_template
    ```

2.  **Back up the database.**

    <details markdown="1">
    <summary>pg_dump using the current <code>.env</code> (needs <code>postgresql-client</code>)</summary>

    ```bash
    cd /opt/deployment/backend/saathi-service/saathi-backend-service
    set -a; source <(grep -E '^(DATABASE_|PG_SSL_MODE)' .env); set +a
    PGPASSWORD="$DATABASE_PASSWORD" PGSSLMODE="$PG_SSL_MODE" pg_dump -Fc \
      -h "$DATABASE_HOST" -p "$DATABASE_PORT" -U "$DATABASE_USER" "$DATABASE_NAME" \
      > ~/saathi_pre_1.5.0_$(date +%Y%m%d%H%M).dump
    ```

    </details>

3.  **Add the new `.env` values.** Every deploy writes `.env` from the backend's
    environment config, so add the values to that config, not to `.env` on the
    host (a host edit is lost on the next deploy).

    | Key | Value |
    |---|---|
    | `MIP_DEFAULT_MAX_PER_CHAT` | `1` |
    | `MIP_SEND_STORY_CHECK_INS` | `true` on dev and QA (the report offer and reminders need it); production: decide at release |
    | `MITRA_API_BASE_URL`, `MITRA_FE_BASE_URL`, `MITRA_FLOW_ROUTE` | per environment, from the Mitra team |
    | `MITRA_REFERENCE_FROM` | from the Mitra team; required (without it the report can't be opened, 503) |
    | `MITRA_CREATE_SESSION_API_PATH`, `MITRA_SESSION_API_PATH`, `MITRA_FE_LOGIN_PATH`, `MITRA_TOKEN_HEADER`, `MITRA_TIMEOUT_SECONDS` | optional; leave empty for the defaults |
    | `SAATHI_FE_BASE_URL` | the default Saathi frontend's address in that environment (https, no trailing `/`) |
    | `CORS_ALLOWED_ORIGINS` (existing key) | check that it lists **every** tenant's frontend domain, also one that shares its host with the backend: `https://domain`, comma-separated, no spaces, no trailing `/`. Users on a domain that is missing return from Mitra to `SAATHI_FE_BASE_URL` |

    Keep every other key as it is. After the deploy, [deploy step 3](#deploy-steps)
    checks that the value reached `.env`.

### Deploy steps

1.  **Deploy the `release-1.5.0_RC<n>` tag** with one of the options below.

    **Option A: Jenkins (standard).** Run the backend deploy job with `repo_ref`
    set to the tag. The job runs [`deploy/ansible/deploy.yml`](../../../../deploy/ansible/deploy.yml):
    it applies the migrations, restarts `saathi-uvicorn` and `saathi-celery`,
    and waits for `/health/` to return 200.

    <details markdown="1">
    <summary>What the playbook does</summary>

    1. Clones `repo_ref` into `/opt/deployment/backend/saathi-service/releases/<timestamp>`.
    2. Fetches `config/secrets.json` (Vault `saathi_gcp_credentials`) and runs `uv sync --frozen`.
    3. Replaces the live directory `.../saathi-backend-service` with the release.
    4. Writes `.env` from Vault `saathi_backend_env` via [`scripts/json2env.sh`](../../../../scripts/json2env.sh).
    5. Runs `manage.py migrate --noinput`.
    6. Renders the systemd units from [`deploy/ansible/templates/`](../../../../deploy/ansible/templates/) and restarts both services.
    7. Polls `http://localhost:9000/health/` (20 tries, 5 s apart).

    There is no automatic rollback. Ports, worker counts and Vault paths are the
    `vars:` in `deploy.yml`; Jenkins can override them.

    </details>

    **Option B: Manual.** Use when Jenkins is unavailable. Run the playbook's
    steps by hand on the backend host, as root.

    <details markdown="1">
    <summary>Manual deployment steps (needs <code>git</code>, <code>uv</code>, <code>jq</code>, <code>curl</code> and the Vault token)</summary>

    ```bash
    sudo -i

    PROJECT=/opt/deployment/backend/saathi-service
    LIVE=$PROJECT/saathi-backend-service
    REL=$PROJECT/releases/$(date +%Y%m%d%H%M%S)
    REPO_URL=<repo_url>              # same value Jenkins passes
    REPO_REF=release-1.5.0_RC<n>
    VAULT=<vault_address>            # deploy.yml vars.vault_address (ends with /)
    TOKEN=$(cat /opt/deployment/.token)

    # 1. Fetch the release, secrets and .env (live site untouched)
    git clone --branch "$REPO_REF" "$REPO_URL" "$REL"
    mkdir -p "$REL/config"
    curl -sk "${VAULT}saathi_gcp_credentials" -H "X-Vault-Token: $TOKEN" \
      | jq '.data.data' > "$REL/config/secrets.json"
    curl -sk "${VAULT}saathi_backend_env" -H "X-Vault-Token: $TOKEN" \
      | jq '.data.data' | bash "$REL/scripts/json2env.sh" > "$REL/.env"

    # 2. Stop services and swap in the release
    #    (deletes the old logs/, as the playbook does; copy them first if needed)
    systemctl stop saathi-uvicorn saathi-celery
    rm -rf "$LIVE" && mv "$REL" "$LIVE"
    cd "$LIVE" && mkdir -p logs

    # 3. Install dependencies and apply migrations 0105–0115
    uv sync --frozen
    uv run --frozen python manage.py migrate --noinput

    # 4. Start services
    systemctl start saathi-uvicorn saathi-celery
    ```

    The systemd units are unchanged. On a new host, render both templates from
    [`deploy/ansible/templates/`](../../../../deploy/ansible/templates/) with the
    `deploy.yml` vars, write them to `/etc/systemd/system/`, then run
    `systemctl daemon-reload` and `systemctl enable saathi-uvicorn saathi-celery`.

    </details>

2.  **Sync the bots.** On the backend host, from the live directory, run the
    five [bot setup scripts](#bot-setup-scripts) **in this order**:
    1. title
    2. MIP summary
    3. MIP check-in writer
    4. profile
    5. saathi (its flow links the title and story bots by route; its
       `other_params` names the check-in writer by route)

    For each script:
    1. Run a **dry run** and review the output.
    2. Run again with `--apply`.
    3. Run the dry run again: it must report `0 to create, 0 to update`.

    ```bash
    cd /opt/deployment/backend/saathi-service/saathi-backend-service
    uv run --frozen python chatbot/scripts/bot_setup/sync_saathi_title_bot.py --company <slug>          # review
    uv run --frozen python chatbot/scripts/bot_setup/sync_saathi_title_bot.py --company <slug> --apply  # answer y
    # same for sync_saathi_mip_summary_bot.py, sync_saathi_mip_check_in_bot.py,
    # sync_saathi_profile_bot.py, then sync_saathi_bot.py
    ```

    The expected first run is listed per script below.

    > **Stop rule.** The files overwrite the managed fields: prompts, settings,
    > voices, vernaculars, flow fields, rules and templates. If a dry run shows
    > a change you didn't plan, production has config that isn't in the files.
    > Stop, add that config to the file (with an UPDATE NOTES entry), and
    > dry-run again before `--apply`.

3.  **Verify.** Migrations applied, the new `.env` value in place, the five
    Saathi bots present, both services active, `/health/` returns 200:

    ```bash
    cd /opt/deployment/backend/saathi-service/saathi-backend-service
    uv run --frozen python manage.py showmigrations chatbot | tail -11   # 0105–0115 all [X]
    grep '^MIP_DEFAULT_MAX_PER_CHAT=' .env                              # MIP_DEFAULT_MAX_PER_CHAT=1
    grep '^MIP_SEND_STORY_CHECK_INS=' .env                              # true on dev and QA
    grep -c '^MITRA_REFERENCE_FROM=.' .env                              # 1
    uv run --frozen python manage.py shell -c \
      "from django.conf import settings; print(settings.MIP_DEFAULT_MAX_PER_CHAT)"   # 1
    uv run --frozen python manage.py shell -c \
      "from chatbot.models import CompanyBot; print(sorted(CompanyBot.objects.filter(company__slug='<slug>', route__in=['/saathi-title', '/saathi-mip-summary', '/saathi-mip-check-in', '/saathi-profile', '/saathi-bot']).values_list('route', flat=True)))"
    # all five routes, including /saathi-mip-check-in
    systemctl is-active saathi-uvicorn saathi-celery
    curl -fsS http://localhost:9000/health/
    ```

### Rollback

Redeploy the previous release tag with Jenkins or the manual steps. Its code
doesn't use the new tables, so they can stay in place.

Revert the bot configuration written by the setup scripts in one of two ways:
- **Per object**, from the Django admin **History**. The reason is
  `<script> 1.5.0`, e.g. `sync_saathi_bot 1.5.0`.
- **From an earlier version of the files:** run
  `git checkout <rev> -- chatbot/scripts/bot_setup/`, then the scripts with
  `--apply`.

Each `--apply` writes a before-snapshot to `logs/bot_setup/<script>/`. Rows the
scripts *created* (e.g. missing voices or vernaculars) have no earlier version;
delete them in admin if needed.

To drop the tables as well, run
`uv run --frozen python manage.py migrate chatbot 0104_media_template`
**before** redeploying, while the 1.5.0 code is still live (the previous
checkout doesn't include `0105`–`0115`). This deletes all MIP rows.

---

## Bot setup scripts

`chatbot/scripts/bot_setup/` holds **one independent script per bot** and the
data each one writes.

### How every script behaves

| Object | Matched by | Missing | Differs from the file | Never |
|---|---|---|---|---|
| Language | ISO code | created | name kept (the table is shared) | renamed / deleted |
| Bot (CompanyBot) | company + route | created | prompt fields, tools, owned `other_params` keys and settings updated | `provider_keys` / `llm_key` touched |
| Voice (STT / TTS / translate / transliterate) | bot + type + language | created | differing fields updated | deleted; fallback rows touched |
| Vernacular (name, intro, error message) | bot + language | created | differing fields updated | deleted |
| Flow | `flow_route` | created | only differing fields updated; links to other bots resolved by route | link cleared because its bot is missing |
| Check-in rule (`saathi` flow) | flow + code | created | updated | deleted |
| Media template (`saathi` flow) | flow + type | created | updated; a stored file is reused when the bytes match, else uploaded under a new name | stored file overwritten; deleted |

Each language has an `enabled` flag: `True` puts it in the flow's `languages`
list (what users can pick); `False` removes it from the list but keeps its
voice and vernacular rows.

Rows in the database but not in the file are listed as `[not managed]` and left
alone. Unchanged rows are not saved, so they get no history row.

**Dry run is the default:** the script prints every change and writes nothing.
With `--apply`, the script:
1. prints the plan;
2. asks once for the bot part (languages, settings, prompts, voices,
   vernaculars) and once for the flow part (flow, rules, templates); `--yes`
   answers yes to both for non-interactive runs;
3. writes a before-snapshot to `logs/bot_setup/<script>/`;
4. saves everything in one transaction, re-reads every written row and prints
   `VERIFIED`. Any mismatch rolls everything back.

Exit codes:

| Code | Meaning |
|---|---|
| 0 | Done, also when a WARNING was printed |
| 1 | Error, nothing written: bad file, unknown company, flow owned by another company, verification failed |
| 2 | Refused, nothing written: breaking tool change without `--allow-breaking`, or no terminal and no `--yes` |

**WARNINGs never stop a run.** They are printed and logged when:
- a voice's provider has no `Provider` row: the voice is skipped and runtime
  falls back to the English voice;
- a flow link's bot doesn't exist yet: the WARNING names the script to run first;
- a stored template file can't be read: it is not compared or replaced.

| Command (from `saathi-backend`) | |
|---|---|
| `uv run --frozen python chatbot/scripts/bot_setup/<script>.py --company <slug>` | dry run |
| `… --apply` | write, asking first |
| `… --apply --yes` | write without asking |
| `… --apply --allow-breaking` | also allow removing a tool or parameter, or making one required |

### 1. `sync_saathi_title_bot.py`: `/saathi-title`

Writes `saathi_title_bot.py`: the bot's prompt, the `generate_title` tool and
settings, the Language rows, and 15 voices (STT, TTS and translate for en, hi,
kn, or, ta). The TextToText voices translate chat titles for non-English chats
(`celery_tasks/title_tasks.py`). It has no flow.

Expected first run: bot UNCHANGED, or UPDATED only where production differs
(review per the stop rule); missing voices CREATED.

### 2. `sync_saathi_mip_summary_bot.py`: `/saathi-mip-summary`

Writes `mip_summary_bot.py`: the bot's prompt, the `submit_tracking_summary`
tool and settings. No languages, voices or flow; the backend calls it directly.

Expected first run: bot CREATED.

### 3. `sync_saathi_mip_check_in_bot.py`: `/saathi-mip-check-in`

Writes `mip_check_in_bot.py`: the bot's prompt, the `write_check_in` tool and
settings. No languages, voices or flow; the backend calls it directly
(`chatbot/services/mip/check_in_messages.py`) to write each check-in message.
The Saathi bot names it by route in `other_params.mip.check_in_bot_route`; when
the row is missing, check-ins are sent with the rule's template wording.

Expected first run: bot CREATED.

### 4. `sync_saathi_profile_bot.py`: `/saathi-profile` + flow `saathi_profile`

Writes `saathi_profile_bot.py`: the bot's prompt, the `submit_user_context` /
`respond_to_user` tools and settings, the Language rows, 20 voices (STT, TTS,
translate, and AI4Bharat transliterate for names and places), 5 vernaculars and
the `saathi_profile` flow.

Expected first run: bot and flow UNCHANGED, or UPDATED only where production
differs; missing voices and vernaculars CREATED.

### 5. `sync_saathi_bot.py`: `/saathi-bot` + flow `saathi`

Writes:
- from `saathi_bot.py`: the bot's prompt, tools, `other_params.mip` (including
  `check_in_bot_route` → `/saathi-mip-check-in`), settings,
  the Language rows, 15 voices, 5 vernaculars and the `saathi` flow (links
  `title_bot` → `/saathi-title` and `story_bot` → `/saathi-mip-summary` by
  route);
- the 8 check-in rules from `mip_check_in_rules.py`;
- MIP_PDF / MIP_DOCX from `saathi_media_templates.py` (files in `media/`).

Expected first run:
- `/saathi-bot` UPDATED: `context`, `tool_context`, `other_params`, plus
  `gateway_model` if production isn't on `anthropic/claude-haiku-5.5`. The
  prompt diff should only be the `### download_file` bot_message bullets, the
  `bot_message` description and the new `CELEBRATORY REPORT (MITRA)` section,
  with `tool change: tool added: start_mip_story` (an added tool is not a
  breaking change, so no `--allow-breaking` is needed).
- Flow `saathi` UPDATED: `story_bot`, plus `title_bot` if not linked.
- 8 rules CREATED.
- Templates UNCHANGED or UPDATED.

### Fresh install

On a new environment with no bot rows:
1. Create the tables, Provider rows and company (the seed isn't needed).
   `prepare_db` also runs the migrations; set `COMPANY_SLUG` to the `<slug>` you
   pass to the scripts.

   ```bash
   COMPANY_SLUG=<slug> uv run --frozen python manage.py prepare_db --schemas shikshalokam
   ```

2. Run the five scripts with `--apply` in the order above.
3. Re-run each dry run: all must report `0 to create, 0 to update`.

If `sync_saathi_bot.py` runs before the title and MIP summary bots exist, it
creates the flow anyway, prints a WARNING naming the missing script, and links
those bots on its next run.

`sync_saathi_bot.py` only stores the check-in writer's route; it does **not**
warn when `/saathi-mip-check-in` is missing. If `sync_saathi_mip_check_in_bot.py`
is skipped, nothing fails, but every check-in is sent with the rule's template
wording. Deploy [step 3](#deploy-steps) checks that the row exists.

---

## References

- Deployment: [`deploy.yml`](../../../../deploy/ansible/deploy.yml),
  [systemd templates](../../../../deploy/ansible/templates/),
  [`json2env.sh`](../../../../scripts/json2env.sh)
- Code: [`mip_models.py`](../../../../chatbot/models/mip_models.py),
  [`enums.py`](../../../../chatbot/models/enums.py),
  [migrations](../../../../chatbot/migrations/),
  [`services/mip/creation.py`](../../../../chatbot/services/mip/creation.py),
  [`common_handler.py`](../../../../chatbot/services/response_handlers/common_handler.py)
- Bot configuration (source of truth): [`chatbot/scripts/bot_setup/`](../../../../chatbot/scripts/bot_setup/)
  (data modules, shared [`engine.py`](../../../../chatbot/scripts/bot_setup/engine.py), the five
  `sync_saathi_*.py` scripts). To keep a copy of a bot's current config, export
  it in Django admin (Company bots → select → **Export selected bots**).
- Future changes:
  1. Edit the bot's data module in `chatbot/scripts/bot_setup/` (prompt,
     settings, voices, languages, flow) and add an UPDATE NOTES entry.
  2. Run that bot's script as a dry run and review the diff.
  3. Run it again with `--apply`.

  Don't edit these bots in admin: the next run overwrites the managed fields.
- Docs: [Models](../models.md), [Enums](../../../backend/enums.md),
  [Developer Setup](../../../setup/developer_setup.md)
