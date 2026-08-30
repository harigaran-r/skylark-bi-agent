# Skylark Drones — monday.com BI Agent

A conversational agent that answers founder-level business questions ("How's
our pipeline looking for the energy sector this quarter?") by querying two
live monday.com boards — **Deals** (sales pipeline) and **Work Orders**
(project execution & billing) — cleaning the messy real-world data on the
fly, and reasoning across both boards.

## Architecture

```
 Browser (frontend/index.html, plain HTML/JS chat UI)
        │  POST /api/chat {session_id, message}
        ▼
 FastAPI app (app/main.py)
        │  in-memory session history
        ▼
 Agent loop (app/agent.py)
        │  Anthropic Messages API, tool-use loop (max 6 rounds)
        ▼
 Tools (app/tools.py)  ──►  DataStore (cached, refreshed every 5 min)
        │                         │
        │                         ▼
        │                  monday.com GraphQL client (app/monday_client.py)
        ▼
 Normalization layer (app/data_normalize.py)
   - drops stray duplicate header rows
   - treats blanks / "#VALUE!" / "N/A" as missing, never as 0
   - splits mixed-unit quantity fields ("580 RKM" → 580, "RKM")
   - canonicalizes sector name variants
   - normalizes dates to YYYY-MM-DD
```

**Why this shape, briefly** (full reasoning in `DECISION_LOG.md`):

- **Purpose-built tools, not a raw GraphQL passthrough.** Claude gets six
  typed functions (`query_deals`, `pipeline_summary`, `sector_performance`,
  `query_work_orders`, `operational_summary`, `get_data_quality_report`,
  `leadership_update_data`) that already filter/aggregate in Python over
  cleaned data. This means every number the agent states is traceable to a
  specific, testable function — the model can't hallucinate a filter that
  silently returns the wrong slice of monday.com's raw column-value JSON.
- **Clean at query time, not at import time.** The boards hold the data
  exactly as a human would enter it in monday.com. Cleaning happens in
  `data_normalize.py` every time it's read, so the agent is robust to new
  messiness appearing later (someone typing "Power line" instead of
  "Powerline" next month doesn't require a data migration).
- **Cache + periodic refresh**, not a live API call per chat turn — keeps
  response latency low and avoids monday.com rate limits, while still being
  "dynamic" per the assignment (default refresh: 5 minutes, configurable).

## Setup

### 1. Import the sample data into monday.com

```bash
pip install -r requirements.txt
export MONDAY_API_TOKEN=<your token from monday.com Admin > API>
python -m scripts.import_to_monday \
    --deals sample_data/Deal_funnel_Data.xlsx \
    --work-orders sample_data/Work_Order_Tracker_Data.xlsx
```

This creates two boards ("Skylark - Deals Pipeline" and "Skylark - Work
Orders") and prints their IDs at the end. The script imports the data
**as-is** — messy header rows, error strings and all — because that's what
the running agent needs to be resilient to.

> Already have the data in monday.com another way (e.g. the built-in CSV
> importer)? Skip this script — just grab the board IDs from the URL bar
> (`monday.com/boards/<id>`). The agent reads columns by title, so make sure
> your column titles match the source spreadsheet headers, or adjust the
> `row.get("...")` lookups in `app/data_normalize.py`.

### 2. Configure the agent

```bash
cp .env.example .env
# fill in: ANTHROPIC_API_KEY, MONDAY_API_TOKEN,
#          MONDAY_DEALS_BOARD_ID, MONDAY_WORK_ORDERS_BOARD_ID
```

### 3. Run locally

```bash
uvicorn app.main:app --reload --port 8000
# open http://localhost:8000
```

### 4. Deploy (hosted prototype)

Any container host works. Example with **Render**:
1. Push this repo to GitHub.
2. New → Web Service → connect the repo → Render auto-detects the
   `Dockerfile`.
3. Add the four environment variables from `.env.example` in the dashboard.
4. Deploy. Render gives you a public `https://<name>.onrender.com` URL —
   that's the link to submit.

(Railway, Fly.io, or a plain VM work the same way — build the Dockerfile,
set the four env vars, expose port 8000.)

## Using the agent

Ask things like:
- "How's our pipeline looking for the energy sector this quarter?"
- "Which sectors have the most receivables outstanding?"
- "Give me a leadership update on overall business health."
- "What data quality issues should I know about?"
- "Show me work orders that are stuck on billing."

The chip suggestions on the chat UI cover these out of the box.

## Project layout

```
app/
  main.py            FastAPI app, /api/chat, /api/health, static frontend
  agent.py            Claude tool-use orchestration loop
  tools.py            Typed BI tools + in-memory DataStore/cache
  monday_client.py    monday.com GraphQL client (read + write)
  data_normalize.py   Cleaning/normalization logic + data-quality reporting
  prompts.py          System prompt
frontend/
  index.html          Single-page chat UI, no build step
scripts/
  import_to_monday.py Setup script: CSV/XLSX → monday.com boards
sample_data/           The two source spreadsheets (for the import script)
DECISION_LOG.md
```

## Known limitations (see DECISION_LOG.md for the full list)

- Session history is stored in-process (`SESSIONS` dict) — fine for a single
  instance prototype; swap for Redis/DB for multi-instance production use.
- No monday.com webhook/push updates — data refreshes on a timer, not
  instantly on board edits (5 min default, tune `DATA_REFRESH_SECONDS`).
- Quantity fields with mixed units (RKM, towers, hectares) are parsed but
  intentionally *not* summed across units — the agent will say so rather
  than produce a meaningless total.
