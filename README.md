# tg-shared-home-and-grocery-bot

A private Telegram bot for one household: a shared shopping checklist that always stays on one
message, a pantry inventory with quantities and expiry dates, and a daily reminder that moves
food out of the danger zone before it is wasted.

The bot works in a Telegram group or in private chats with allowlisted accounts. Every member sees
the same list and the same stock. Send /add milk and eggs ran out to turn one sentence into a
reviewable set of actions; bare messages receive a short help prompt instead. Barcode photos add
products to the pantry without typing.

## Why this exists

Households are bad at remembering two things: what is already at home, and what is about to expire.
A shared notes app becomes stale, a paper list stays in one kitchen, and four people each buy milk.
This bot keeps one SQLite database for the whole household, one editable checklist message, and a
scheduler that only alerts once per item per local day even after a restart.

## What it does

- Keeps one live shopping checklist per household, grouped by supermarket aisle.
- Edits that same Telegram message in place whenever a checkbox is tapped; no message spam.
- Makes the toggle idempotent under duplicate callbacks by carrying the rendered state in the
  callback data and comparing it under an immediate SQLite write lock.
- Moves all checked items into pantry stock in one transaction, linking each shopping row to its
  new pantry row.
- Tracks quantity, unit, aisle, storage location, optional expiry date, and optional barcode.
- Parses /add free text with an optional OpenAI-compatible endpoint, validates every action with
  pydantic, and falls back to deterministic rules when the endpoint is missing or unhealthy.
- Previews parsed actions with Apply and Discard buttons; nothing changes before confirmation.
- Sends one card per expiring item each day at the configured hour. Consumed, extend, and restock
  actions mutate the database and rewrite the card into a resolved state.
- Claims a per-item, per-local-day key in job_dedupe before each expiry card. A failed send releases
  the claim so the next run retries, and only successful sends are written to action_log.
- Reads EAN-8, UPC-A, and EAN-13 barcodes from photos when pyzbar and Pillow are installed, validates
  the checksum, consults a local cache, and asks for a product name when decoding is unavailable.
- Uses SQLite WAL mode, foreign keys, a five-second busy timeout, and ordered migrations tracked in
  schema_migrations.

## Architecture

```mermaid
flowchart LR
    U[Household member] -->|commands and /add text| TG[Telegram Bot API]
    U -->|barcode photo| TG
    TG -->|long polling| D[aiogram Dispatcher]
    D --> M[AccessMiddleware: allowlist and Services injection]
    M --> R[Routers: common, shopping, pantry, add, scan, fallback]
    R --> FSM[FSM: AddItem, Consume, Scan]
    R --> DB[(SQLite WAL)]
    R --> P[PantryParser]
    P -->|key configured| LLM[OpenAI-compatible chat completions]
    P -->|unavailable or invalid| F[Deterministic rule fallback]
    R --> B[BarcodeService]
    B -->|optional pyzbar decoder| DB
    S[APScheduler daily job] --> DB
    S -->|idempotent expiry cards| TG
    DB --> L[job_dedupe: local-day claims]
    DB --> A[action_log: audit trail]
```

The application is wired once in bot/factory.py. AccessMiddleware runs as an outer middleware on
messages and callback queries: it rejects anyone outside ALLOWED_USER_IDS and injects the shared
Services container. Each feature router is built by a build_router() function so tests can create a
fresh dispatcher per scenario without sharing router parent state.

The scheduled job is an AsyncIOScheduler cron trigger at EXPIRY_ALERT_HOUR:EXPIRY_ALERT_MINUTE in
TZ, with coalesce enabled, max_instances=1, and a one-hour misfire grace period. Each item gets a
job_dedupe key of expiry-alert:<item_id>:<local-date>. The job claims that key before sending,
releases it when Telegram returns an error so the next run can retry, and appends to action_log only
after a successful send. Per-item failures are logged and the job keeps going.

## FSM and flow

```mermaid
stateDiagram-v2
    [*] --> Idle
    Idle --> AddName: /add with no text
    AddName --> AddQuantity: product name
    AddQuantity --> AddQuantity: invalid quantity
    AddQuantity --> AddCategory: number and optional unit
    AddCategory --> AddLocation: aisle button
    AddLocation --> AddExpiry: location button
    AddExpiry --> AddExpiry: unreadable date
    AddExpiry --> AddConfirm: date or skip
    AddConfirm --> Idle: confirm yes or no
    Idle --> ConsumeQuantity: pantry:consume:<id>
    ConsumeQuantity --> ConsumeQuantity: invalid amount
    ConsumeQuantity --> Idle: number or all
    Idle --> ScanPhoto: /scan
    ScanPhoto --> ScanName: photo without a cached barcode
    ScanName --> Idle: product name
    AddName --> Idle: /cancel
    AddQuantity --> Idle: /cancel
    AddCategory --> Idle: /cancel
    AddLocation --> Idle: /cancel
    AddExpiry --> Idle: /cancel
    AddConfirm --> Idle: /cancel
    ConsumeQuantity --> Idle: /cancel
    ScanPhoto --> Idle: /cancel
    ScanName --> Idle: /cancel
```

Unknown text inside a state re-prompts instead of silently dying. /cancel clears every state and any
pending confirmation for that user. A stale button that no longer fits the current state is answered
with a short toast by the fallback callback handler.

## Bot commands

| Command | What happens | Data touched |
| --- | --- | --- |
| /start | Welcome card, household member count, quick action keyboard | households, household_members |
| /help | Command and natural-language reference | none |
| /list | Opens the live shared checklist | shopping_items, group_messages |
| /add <text> | Parses the sentence and posts an Apply/Discard preview | LLM or rules, then stores on Apply |
| /add | Starts the manual name to confirm FSM | pantry_items on confirm |
| /shop | Alias for /list | shopping_items, group_messages |
| /pantry | Paginated inventory grouped by storage location | pantry_items |
| /expiring | One expiry card per item inside the window | pantry_items |
| /scan | Asks for a barcode photo, then adds the product | barcode_cache, pantry_items |
| /household | Household title, member ids, roles, join dates | households, household_members |
| /stats | List counts, stock counts, expiring count, consumed count | shopping_items, pantry_items |
| /cancel | Clears FSM state and any pending confirmation | FSM storage, confirmations |

## Inline button reference

All callback data is produced by typed aiogram CallbackData factories in bot/callbacks.py. Raw
callback strings are never split by hand.

| Button label | Callback data | Behaviour |
| --- | --- | --- |
| Item checkbox | shop:toggle:<item_id>:<state> | Flips open and bought for that item, rewrites the checklist message in place, answers the callback with a toast |
| Move checked to pantry | shop:all:: | Moves every bought row into pantry stock in one transaction and posts a summary |
| Discard checked | shop:clear_bought:: | Asks for confirmation before removing checked rows without stocking them |
| Yes, discard | clear:yes | Executes the pending clear confirmation, even while an FSM flow is active |
| Cancel (clear) | clear:no | Drops the pending clear confirmation |
| Yes, do it | confirm:yes | Confirms the manual AddItem entry |
| Cancel (manual) | confirm:no | Discards the manual AddItem entry |
| Use <item> | pantry:consume:<item_id> | Starts the Consume FSM and asks for a quantity |
| Extend 3d (pantry) | pantry:extend:<item_id> | Pushes the expiry date out by three days |
| Consumed | expiry:consume:<item_id> | Marks the whole item consumed and resolves the card |
| Extend 3d (expiry card) | expiry:extend:<item_id> | Extends from today or the current date and re-renders the card |
| Add to shopping list | expiry:restock:<item_id> | Adds a fresh open shopping row and resolves the card |
| Apply all | add:apply:<token> | Applies a parsed preview and reports counts |
| Discard | add:discard:<token> | Drops a parsed preview without writing |
| Aisle button | flow:category:<category> | Stores the aisle in the AddItem FSM |
| Location button | flow:location:<location> | Stores fridge, freezer, or pantry in the AddItem FSM |
| Page arrows and counter | nav:page:<page>:shop, nav:page:<page>:pantry | Re-renders the same message on the requested, clamped page |
| Menu actions | menu:list, menu:pantry, menu:expiring, menu:stats | Opens the matching screen from a start or help card |

Every callback path calls callback.answer(), including denial, stale preview, unknown menu action,
and the final fallback. The checklist edit helper tolerates Telegram's "message is not modified" and
deleted-message errors.

## Natural language parsing

Only /add <text> invokes the parser. When OPENAI_API_KEY is set, those messages go to an
OpenAI-compatible /chat/completions endpoint with response_format {"type": "json_object"}. The reply is stripped of Markdown fences, parsed as JSON,
validated with pydantic, normalised against a fixed taxonomy, and capped at 25 items. Unknown action
types are dropped. The client retries timeouts, HTTP 429, and 5xx responses up to three attempts with
exponential backoff and jitter, then raises a typed LLMError.

Without a key, or when the endpoint fails or returns invalid JSON, the deterministic fallback handles
the documented patterns:

| Message | Parsed action |
| --- | --- |
| /add milk and eggs ran out | add_to_shopping_list with milk and eggs |
| /add put 2 chicken in the freezer expiring Friday | add_pantry_item, location freezer, date resolved to the next Friday |
| /add bought 2 milk | add_pantry_item |
| /add used 2 eggs | consume_item with quantity 2 |
| /add what is in the freezer? | check_inventory with scope freezer |

Units are normalised to pcs, g, kg, ml, l, pack, and bunch. Categories are inferred from a keyword
taxonomy with explicit frozen and canned markers. Weekday, ISO, day-first, month-name, and "in N
days" expiry phrases resolve against the injected current date.

## Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| BOT_TOKEN | required | Telegram bot token from @BotFather |
| ALLOWED_USER_IDS | empty | Comma-separated numeric Telegram ids; empty denies everyone |
| DATABASE_PATH | data/pantry.db | SQLite file; the parent directory is created |
| DEFAULT_HOUSEHOLD_TITLE | Our Home | Title shown on lists, pantry, statements, and cards |
| EXPIRY_ALERT_HOUR | 8 | Hour of the daily expiry job, 0 to 23 |
| EXPIRY_ALERT_MINUTE | 0 | Minute of the daily expiry job, 0 to 59 |
| EXPIRY_WINDOW_DAYS | 3 | Items expiring within this many days are alerted |
| TZ | UTC | IANA time zone for the cron trigger and daily dedupe boundary |
| OPENAI_BASE_URL | https://api.openai.com/v1 | OpenAI-compatible base URL, without /chat/completions |
| OPENAI_API_KEY | empty | Enables the language-model parser when non-empty |
| OPENAI_MODEL | gpt-4o-mini | Model name sent to the endpoint |
| LLM_TIMEOUT_SECONDS | 30 | Per-request HTTP timeout |
| LLM_MAX_RETRIES | 3 | Attempts for timeout, 429, and 5xx responses, capped at 3 |
| LOG_LEVEL | INFO | DEBUG, INFO, WARNING, ERROR, or CRITICAL |
| LOG_JSON | true | One JSON object per log line when true |
| ENVIRONMENT | production | Free-form environment label included in logs |

Settings validation lives in config.py and reads os.environ only there. Settings.from_env(environ=...)
accepts an explicit mapping so tests never read the developer's environment.

## Data model

All timestamps are ISO-8601 UTC strings. Dates are YYYY-MM-DD strings. Quantities are REAL values
greater than zero and are checked in the store and by a SQLite CHECK constraint.

| Table | Purpose | Key columns |
| --- | --- | --- |
| households | One row per household | id TEXT PK, title, created_at |
| household_members | Telegram ids that share the household | household_id, user_id, role, joined_at |
| shopping_items | Shared checklist | id, household_id, name, quantity, unit, category, status, added_by, bought_at, pantry_item_id |
| pantry_items | Fridge, freezer, and pantry stock | id, household_id, name, quantity, unit, category, location, expires_on, barcode, consumed_at |
| barcode_cache | Barcode to product mapping | barcode TEXT PK, name, brand, category, updated_at |
| group_messages | The one checklist message per household | household_id, kind, chat_id, message_id |
| action_log | Audit trail for applied actions and successful alerts | id, household_id, user_id, action, payload_json, created_at |
| job_dedupe | Atomic per-key scheduling claims for expiry cards and restocks | key TEXT PK, household_id, action, created_at |
| schema_migrations | Applied migration versions | version INTEGER PK, name, applied_at |

Migrations are an ordered list in db/migrations.py. The runner creates schema_migrations, reads the
applied versions, and applies each missing migration inside BEGIN IMMEDIATE. Running initialize()
twice is a no-op. WAL, foreign_keys=ON, busy_timeout=5000, and synchronous=NORMAL are applied to
every connection.

## Quickstart

Python 3.11 or newer is required; the project is tested on 3.11 and 3.12.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
cp .env.example .env
# Set BOT_TOKEN and ALLOWED_USER_IDS in .env, then:
python main.py --check
python main.py
```

Add the bot to a Telegram group, send /start in that group, and all allowlisted members share the
same household. To run the suite and the linter:

```bash
python -m pytest -q
python -m ruff check .
make test PYTHON=/path/to/venv/bin/python
```

Barcode decoding is optional. Install the vision extra to enable the pyzbar decoder:

```bash
python -m pip install -e ".[vision]"
```

## Testing

The test suite is fully offline and deterministic. It builds real aiogram Update, Message, and
CallbackQuery objects, drives the production dispatcher with await dp.feed_update(bot, update), and
uses a RecordingSession that records outgoing Bot API methods instead of talking to Telegram.

- httpx.MockTransport serves every LLM response, timeout, and invalid payload.
- A MutableClock is injected into Services, the expiry job, and the stores so dates never depend on
  the wall clock.
- The barcode decoder and photo downloader are injected fakes.
- SQLite tests use a per-test temporary database and real WAL pragmas.
- No network, no sleeps, no skipped tests, no real bot token.

Coverage includes settings validation, multi-item parsing, pydantic rejection, LLM timeout and
invalid JSON fallback, unit normalisation, the 25-item cap, WAL and migration idempotency, quantity
constraints, concurrent toggles, the bought-to-pantry transaction, duplicate-callback races for
previews, manual confirmations, and expiry restocks, scoped inventory queries, expiry window bounds,
local-day alert dedupe, failed-send retry, every expiry card action, barcode cache hits and misses,
decoder failure, the full manual add FSM, /cancel, bad quantity and non-finite amount re-prompts,
preview apply and discard, scanning, pagination bounds, checklist retirement between chats,
authorization denial, menu buttons, fallback callbacks, and the error handler.

Run it from the repository root:

```bash
python -m pytest -q
python -m ruff check .
python main.py --check
```

## Project layout

```text
config.py                 Settings, environment parsing, allowlist, token validation
logging_setup.py          Stdlib logging with an optional JSON formatter
time_utils.py             UTC, ISO, day windows, and human date labels
main.py                   Entrypoint, --check mode, polling, scheduler, and shutdown
bot/
  callbacks.py            Typed CallbackData factories
  factory.py              Bot, Dispatcher, routers, commands, error handler
  keyboards.py            Inline keyboards for every screen
  middlewares.py          Allowlist access control and Services injection
  pending.py              Clock-injected proposal and confirmation stores
  render.py               HTML-safe cards, tables, pagination, and summaries
  screens.py              Shared checklist, pantry, expiry, stats, household screens
  services.py             Services container and build_services()
  states.py               AddItem, Consume, and Scan FSM states
  handlers/               common, shopping, pantry, add, scan, fallback routers
db/
  database.py             aiosqlite connections, WAL pragmas, migrations, transactions
  migrations.py           Ordered schema and index migrations
  models.py               Typed dataclasses and quantity formatting
  pantry_store.py         Households, shopping, pantry, barcode cache, messages, action log
nlp/
  taxonomy.py             Fixed units, categories, locations, and keyword inference
  pantry_parser.py        LLM validation, date resolution, and deterministic fallback
services/
  actions.py              Apply validated parser actions
  llm.py                  OpenAI-compatible client with retries and strict JSON parsing
vision/
  barcodes.py             EAN/UPC validation, optional pyzbar decode, cache-first lookup
scheduler/
  expiry_alerts.py        Idempotent daily alert job
  scheduling.py           AsyncIOScheduler and cron trigger
tests/                    Offline pytest suite with dispatcher-level coverage
```

## Deployment

The image is a two-stage Python 3.12 slim build that installs the package into /opt/venv and runs as
an unprivileged user with /data as the only volume.

```bash
cp .env.example .env
docker compose up -d
docker compose logs -f bot
```

docker-compose.yml pins the image tag, reads .env, mounts the pantry-data volume at /data, sets
DATABASE_PATH=/data/pantry.db, drops all capabilities, enables no-new-privileges, and runs the app's
--check mode as its healthcheck. A systemd unit or any process supervisor works the same way: run
python main.py with the documented environment variables.

The expiry job runs inside the bot process. Only one instance should poll the same bot token, so run
one bot process per household. APScheduler coalesces missed runs and allows at most one concurrent
execution.

## Privacy

The bot is private by design. AccessMiddleware drops every message and callback from a Telegram id
that is not in ALLOWED_USER_IDS before any handler or database write runs. Group members must each be
allowlisted; adding the bot to a group is not enough.

Household data lives in one local SQLite file. There is no analytics endpoint, no telemetry, no
third-party database, and no outbound HTTP except the optional OpenAI-compatible endpoint. When that
endpoint is configured, the raw household message and the parsing rules are sent to it; quantities,
product names, and dates are inferred from that message. If the key is empty, no message ever leaves
the host.

The database stores numeric Telegram user ids, household membership, product names, quantities, and
expiry dates. Logs include user ids only in structured access-denied and job-failure records. Delete
DATABASE_PATH to erase all household state. Do not commit .env, *.db, or the data directory; the
included .gitignore excludes them.

## License

MIT. See LICENSE for the full text.
