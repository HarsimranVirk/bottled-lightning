# AGENTS.md — bottled-lightning

A local FastAPI + Playwright app that extracts data from Salesforce Lightning
list views we have no REST API access to. Python backend (threads, SQLite),
React + Salt DS frontend. Layout: `app/` (config, db, core, salesforce, jobs,
pipeline, api, workflows, devtools, main, updater), `frontend/`, `tests/`,
`docs/` (design records — reference, not a gate).

## How to work here

- **Design goes through the human; you implement.** Plan first (files, behaviour,
  how to verify), get approval, then implement. Do only what was asked — answer
  questions and investigate bugs, but never turn them into unrequested changes.
- **Minimal diff.** Code is a liability — we are not in the business of
  producing more LOC for its own sake. Change the least code that fully solves
  the task, keep it unbloated and simple. No speculative helpers or options, no
  drive-by refactors or renames, no new file/table/endpoint unless the task
  justifies it. Prefer deleting code.
- **Readable over clever.** A few named steps beat one dense expression. If a
  line needs a mental stack to follow, split it.
- **Never escape types.** Python: no `Any`, `object`, bare `dict`/`list`,
  `cast`, `# type: ignore`. TypeScript: no `any`, `as unknown as`. Model shapes
  with `StrEnum`, `NewType`, frozen dataclasses, `TypedDict`, `Protocol`.
- **Document on hover.** Every function, method and class gets a docstring: what
  it does, who calls it, units/formats, failure modes, and a dummy-data example
  for non-obvious flow (e.g. `("row", epoch=3)` → `["Dev-A", 1]` → result).
  Every field gets an attribute docstring (shape, example, what `None` means).
  TypeScript: same via JSDoc. Update docs in the same change as the code.
- Close a task by reporting what changed, why, and the gate results.

## Salesforce org facts (learned the hard way — trust these)

- Sessions are host-locked to `hffc.lightning.force.com`; the REST API rejects
  them. Server-side API automation is impossible — do not retry that path.
- `sid` cookies die on browser restart. Survive via Playwright `storage_state()`
  snapshots stored in the `sessions` table of `data/app.db`, injected at launch.
- Extraction must use Playwright locators (`get_by_text`); `page.evaluate()` sees
  nothing (locked shadow DOM) and silently returns 0 rows.
- Use the Printable View popup for all rows; scrolling only sees rendered rows.
- Keys look like `Deviation-28102026-484106` (8-digit DDMMYYYY middle). Safe
  pattern: `Deviation-\d+-\d+`.
- Object: `Consumer_Loan_Deviation__c` (prefix `a2f`); list view
  `fcf=00BNo000006HMof`.
- Always cross-check the extracted count against the list header's "N items".
- The bare "EMI-" line is pre-calculated — never store it. The deck's EMI is
  "EMI & other fixed payments incl. HFFC Loan". Amounts use Indian grouping
  (25,50,000); tenure is in months.

## Commands

    source .venv/bin/activate
    python -m app.main                  # backend on :8765
    python -m app.salesforce.login      # manual login when session expires
    python -m unittest discover -s tests
    mypy --strict app tests
    npm --prefix frontend run typecheck
    npm --prefix frontend test -- --run
    ruff check app/ frontend/           # after every edit; fix everything

## Rules

- NEVER commit `data/` (contains the live session token). Same for `auth.json`
  and `sf_profile*/`.
- Releases: tag `vX.Y.Z` on `main` and push it; the tag is the version, CI stamps it into the
  wheel. `app/__init__.py` keeps the `0.0.0.dev0` placeholder — never edit it to release.
- Playwright async API only, on the browser runtime thread/loop. No
  `sync_playwright`, no second event loop.
- API: plural nouns, HTTP methods for actions, sub-resources not verbs
  (`/api/views/{id}/jobs`).
- Frontend follows the generated API types; no client-side business rules. Data
  tables reuse `TableFilter.tsx` / `TableRangeFilter.tsx`.
- The DB explorer (`/dev/db`) stays hidden, localhost-only, and never exposes
  `sessions`. Retention purges are manual, confirmed, dry-run first.
- Clean up scratch files anywhere on the system before finishing.
