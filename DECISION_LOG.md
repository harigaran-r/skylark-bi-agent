# Decision Log

## Key assumptions

- **"Founder-level questions" means aggregated, narrative answers, not raw
  exports.** Every tool returns both a headline aggregate and a small sample
  of underlying rows, so the agent can back up a claim if pressed but doesn't
  lead with a table.
- **Missing ≠ zero.** ~52% of deals have no recorded value and ~75% have no
  closure-probability rating; several Work Order financial cells contain
  literal `#VALUE!` strings. Treating any of these as 0 would make pipeline
  and revenue totals look artificially small and mislead a founder into
  under- or over-reacting. Every aggregate reports how many records were
  excluded for missing data alongside the number.
- **"This quarter" is ambiguous** (calendar vs. Skylark's fiscal year, which
  the source data hints runs Apr–Mar, e.g. "FY25-26" invoice numbers). The
  agent defaults to calendar quarter and states that assumption in one
  clause rather than blocking with a clarifying question — a wrong guess on
  a scoping assumption is cheap to correct in the next turn, but blocking on
  every ambiguous quarter/sector question would make the agent tedious to
  use. It does ask a clarifying question when the ambiguity is large enough
  that guessing wrong would materially mislead (e.g. "revenue" could mean
  invoiced, billed, or collected amount — these differ by ~30% in this
  dataset).
- **Two boards, joined only by shared vocabulary, not a formal foreign key.**
  Deals and Work Orders share "Sector" and an owner/BD code space but don't
  share a clean deal ID (Work Orders has its own serials like
  `SDPLDEAL-075`, and deal names are recurring aliases like "Sasuke" reused
  across multiple companies). `sector_performance` therefore joins at the
  sector level, which is reliable, rather than attempting fragile per-deal
  matching by name.
- **Read-only, as specified.** The agent never writes back to monday.com;
  `monday_client.py`'s write methods exist solely for the one-time import
  script, not for anything the chat agent calls.

## Trade-offs chosen, and why

| Decision | Alternative considered | Why this choice |
|---|---|---|
| Purpose-built typed tools (`pipeline_summary`, `sector_performance`, etc.) instead of one generic "run a GraphQL query" tool | Give the model raw query access for max flexibility | A generic tool lets the model construct its own filters/aggregations over raw column-value JSON — fast to build, but any number in the final answer becomes untraceable and hard to unit-test. Typed tools mean every stated figure maps to one Python function I can test in isolation (see the compile/smoke checks run during development). Cost: less flexible for truly novel ad-hoc questions; mitigated by `query_deals`/`query_work_orders` as flexible fallbacks. |
| Clean at **query time** in Python, not at **import time** into monday.com | Pre-clean the CSVs before importing so monday.com holds tidy data | Real monday.com boards get messier over time as humans keep typing into them — a solution that only works on data cleaned once at setup doesn't survive contact with actual use. Cost: every read pays a small normalization cost; negligible at this data volume. |
| In-memory cache refreshed every 5 minutes, not a live API call per message | Query monday.com fresh on every turn | monday.com's complexity-based rate limits make per-turn live calls risky in a multi-turn conversation, and add latency to every message for data that doesn't change second-to-second. Cost: up to 5 minutes of staleness after a board edit; acceptable for exec BI, not for e.g. a live ops dashboard. |
| In-memory session store (Python dict) | Redis / DB-backed sessions | Correct scope for a single-instance 6-hour prototype; called out explicitly as a "would change for production" item rather than silently accepted as fine forever. |
| Plain HTML/JS chat UI, no framework | React/Next.js frontend | Zero build step, one file, nothing to deploy separately — the fastest path to "testable without local setup" for reviewers. Would revisit for a real product UI. |
| Excel-error / mixed-unit fields kept as **text** columns on import, parsed defensively at read time | Force everything into monday.com "numbers" columns at import | monday.com's numbers column type would silently reject or mangle `#VALUE!` and `580 RKM` on import. Keeping them as text on the board and parsing defensively downstream preserves the original (messy) values for anyone auditing the board directly, and lets the agent be honest about what it can't parse instead of the import script quietly dropping data. |

## What I'd do differently with more time

- **Fiscal-quarter awareness.** Detect and use Skylark's actual fiscal year
  (evidence points to Apr–Mar) instead of defaulting to calendar quarters,
  and let the user toggle between the two.
- **Deal ↔ Work Order linking heuristic.** Attempt fuzzy matching on
  (deal name + client/customer code + rough date window) to join the two
  boards at the individual-deal level, not just by sector, with a confidence
  score surfaced to the user — currently sector-level joins are the safe
  floor, but a founder will eventually ask "did the Sasuke/COMPANY124 deal
  ever get delivered?" and the agent can't answer that today.
- **Automated data-quality alerts, not just on-demand reporting.** A
  scheduled job that flags new anomalies (e.g. a newly-appeared `#VALUE!`,
  a sector name that doesn't match the canonicalization table) as boards are
  edited, rather than only surfacing quality issues when asked.
- **Real evaluation set.** A held-out list of ~20 founder-style questions
  with hand-checked expected answers, run against the agent on every change,
  to catch regressions in tool selection or arithmetic — not built here due
  to time, but the highest-value next investment for trustworthiness.
- **Webhooks instead of polling** for near-real-time refresh without hitting
  rate limits.
- **Persistent sessions** (Redis) and basic auth in front of the chat UI
  before this touches anything beyond a demo.

## How I interpreted "prepare data for leadership updates"

Rather than a separate document-generation pipeline, I added a dedicated
`leadership_update_data` tool that assembles pipeline health, operational
health, per-sector rollups, data-quality caveats, and a small set of
founder-relevant "watch-outs" (stuck invoices, paused projects, high-
probability deals whose close date has slipped into the past) in one
consistent snapshot. The system prompt then instructs the agent to turn that
into a skimmable structured brief — Headline / Pipeline health / Delivery &
collections health / Risks / Data caveats — directly in the chat, on demand
("give me a leadership update"). This was chosen over a scheduled
PDF/PowerPoint export because the assignment's core deliverable is a
*conversational* agent; a founder is far more likely to ask for this ad hoc
mid-conversation than to want a recurring emailed document, and the same
underlying tool could later be wired to a scheduled job or export button
without changing the data logic.
