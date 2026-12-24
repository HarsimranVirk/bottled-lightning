# bottled-lightning

Salesforce UI Automation Webapp — captures data out of Lightning and pours it
into SQLite.

Extract data from Salesforce Lightning list views without admin access to the
org's REST API. A Python (FastAPI) backend drives a headless Playwright browser
through the Salesforce UI the same way a user would, and stores results.

## Why this architecture

- The org locks Lightning sessions to the Lightning domain and denies the REST
  API for browser sessions, so server-side API authentication is not possible
  per user. UI automation is the only working path without an admin-granted
  Connected App.
- Extraction avoids the virtualized Lightning data table by using the
  **Printable View** (renders every row in one page), with scroll-scanning as
  fallback.

## Install

Releases ship a wheel plus a small launcher bundle:

1. Download `bottled-lightning-launchers.zip` from the latest GitHub release
   (optionally also the `.whl` into the same folder for an offline install).
2. Unzip, then start it from a terminal — Finder double-click can be blocked by
   Gatekeeper/SmartScreen, but a terminal launch is not:
   - **macOS**
     ```bash
     cd ~/bottled-lightning-launchers
     ./start.command
     ```
     If it says “permission denied”, run `chmod +x start.command` once. If macOS
     specifically blocks the file, `xattr -dr com.apple.quarantine .` is the fallback.
   - **Windows** (PowerShell)
     ```powershell
     cd $HOME\Downloads\bottled-lightning-launchers
     .\start.bat
     ```
     If SmartScreen appears: **More info → Run anyway**. `Unblock-File .\start.bat` is the
     fallback if Windows refuses to run it.
3. The launcher creates a private virtualenv, installs the app (from the
   neighbouring wheel, or the newest release if none is present), fetches the
   Chromium build Playwright needs, starts the webapp and opens the browser
   (the console prints the LAN URL too).

Requires Python 3.14+ on `PATH` (macOS: `brew install python@3.14`; Windows:
python.org installer with "Add python.exe to PATH").

Runtime state lives outside the app, so updating never touches it:

    macOS:   ~/Library/Application Support/bottled-lightning/data
    Windows: %LOCALAPPDATA%\bottled-lightning\data
    Linux:   ~/.local/share/bottled-lightning/data

(A source checkout keeps using `./data`.)

## Updates

The app *checks* GitHub releases; it never installs one by itself. Shortly after
startup (and every ten minutes after, via a six-hour cache) it asks the Releases
API for the newest release so the home card can report that an update is
available. Installing is always a click.

The home card lists the newest five releases with the running one marked, so any
of them can be installed — including an older one to roll back a bad release.
Installing downloads the wheel, verifies its version and sha256, installs it into
the app's own virtualenv and restarts (keeping the same terminal window). When
extraction jobs or a manual login are running the card says so and the install
waits for the queue to drain, then lands by itself. Rolling back over a migrated
database is allowed: the updater snapshots `data/app.db` into `data/db-backups/`
first and the rolled-back app leaves a newer `user_version` untouched.

    SF_UPDATE_ALLOW_SOURCE=1        # let a source checkout install releases
    SF_UPDATE_CHECK_HOURS=6         # cache TTL for successful checks

`GET /api/updates` reports the state, `POST /api/updates/checks` forces a check,
`GET /api/updates/releases` lists the picker's releases and
`POST /api/updates/installations` (body `{"tag": "v0.5.6"}`, or no body for the
newest) queues an install. A missing repo or release is reported as "up to date",
so a not-yet-created GitHub repo is harmless. Source checkouts never self-install
(`SF_UPDATE_ALLOW_SOURCE=1` overrides).

## Development setup (Python 3.14+)

    python3.14 -m venv .venv
    source .venv/bin/activate
    pip install -r requirements.txt
    pip install -r requirements-dev.txt  # type checker for dev
    playwright install chromium    # first time only (also re-run after a
                                   # playwright upgrade — browser builds are pinned)

One-time login (opens a browser window; saves the session snapshot to the
`sessions` table in `data/app.db`):

    python -m app.salesforce.login

Run the webapp (reachable on the local network):

    python -m app.main                      # binds 0.0.0.0:8765 and prints the LAN URL
    # or: uvicorn app.main:app --host 0.0.0.0 --port 8765
    # frontend: see frontend/ (Vite + TypeScript) — `npm run dev` proxies /api to :8765
    mypy --strict app tests                  # Python typecheck
    npm --prefix frontend run typecheck      # TypeScript typecheck (strict)

### Live Salesforce specs (Python debugging)

`tests/live/` holds read-only specs that drive the real Lightning UI through the same
`BrowserRuntime` the app uses. They are plain `unittest` — pytest is not needed — and are
skipped automatically when no session is saved.

Live modules are named `live_*.py`, **not** `test*.py`, so the normal suite
(`python -m unittest discover -s tests`) and the VS Code Testing sidebar never discover
them. Run them explicitly:

    python -m unittest tests.live.live_deviations_z02_list -v
    python -m unittest discover -s tests/live -p "live_*.py" -v

The launch configs in `.vscode/launch.json` run **the file you are editing** (each live
module ends with `unittest.main()`):

- **Live: Inspector (current file)** — sets `PWDEBUG=1`: the browser runs headed, the
  Inspector pauses before each action, highlights the element being acted on, shows the
  actionability log, and lets you step, resume, pick a locator and live-edit locators.
- **Live: pick locators (current file)** — opens the rendered list view and stops there
  with the Inspector overlay, so Pick Locator and the locator field can be used without
  stepping through every action (`SF_LOCATORS=1`; `page.pause()` opens the Inspector by
  itself).
- **Live: DevTools console (current file)** — sets `PWDEBUG=console`: browser DevTools get
  a `playwright` object (`playwright.$()`, `playwright.inspect()`,
  `playwright.selector($0)`).
- **Live: all live specs (trace only)** — runs every spec under `tests/live/`; each run
  records a trace to `data/traces/`, which `playwright show-trace <file>` replays with DOM
  snapshots, network, console and the exact locator of each action.

The Testing sidebar's play button does **not** set `PWDEBUG`, so tests run without the
Inspector there; use the launch configs above when you want to watch and highlight.

At a breakpoint, `await page.locator("text=Printable View").highlight()` in the Debug
Console highlights any locator in the browser.

The Playwright *VS Code extension* itself only runs Node/TypeScript specs (its
hover-to-highlight is registered for JS/TS only). The Inspector and trace viewer above are
its Python equivalents.

## Dev tools

A read-only SQLite explorer is available by default at `/dev/db`, hidden from the main
navigation and linked from `/dev/states`:

    python -m app.main
    # open http://localhost:8765/dev/db
    # or use the link at http://localhost:8765/dev/states

Set `SF_DEV_TOOLS=0` to disable it. It is localhost-only by default;
`SF_DEV_TOOLS_ALLOW_REMOTE=1` is the explicit opt-in for LAN access. The token-bearing
`sessions` table is hidden and blocked by the read-only authorizer. CSV and real Excel
(`.xlsx`) exports are supported for the current query. The same page has two manual
retention actions: **Purge current data** keeps 24 hours of work items, and **Purge
historical data** keeps 90 days of approved-deviation snapshots. See `docs/dev-tools.md`
for the safety rules.

## Layout

    app/main.py        FastAPI app + `main()` entry point, serves the SPA
    app/config.py      settings (org URL, data dir, workers, update policy)
    app/db/            SQLite connection + schema/migrations
    app/core/          domain models, statuses, workflow seam, repositories
    app/salesforce/    async browser runtime, session snapshot, tabs, login CLI,
                       list page, object adapters
    app/jobs/          persisted queue: dispatcher, worker, auth gate, logger
    app/pipeline/      list watcher, reconciler, closure resolver
    app/api/           FastAPI routes, schemas, services
    app/workflows/     workflow implementations (deviations_z02, lms2_approval)
    app/devtools/      dev-only read-only DB explorer service
    app/utils/         shared async DOM helpers and JsonValue
    app/updater.py     GitHub-release self-update (check, verify, install, restart)
    launchers/         start.command (macOS), start.bat (Windows), release lookup
    tests/             backend unit tests (`python -m unittest discover -s tests`)
    frontend/          React (Vite) + Salt DS SPA (TypeScript, strict); /api
                       proxied to the backend
    pyproject.toml     wheel packaging (frontend/dist is bundled as app/web)

## API

    GET    /api/deviations                       item list (?status, ?decision, ?query, …)
    GET    /api/deviations/{key}                 item detail: fields, attributes, refs
    PATCH  /api/deviations/{key}/field-values    propose field edits
    DELETE /api/deviations/{key}/field-values    discard proposals
    POST   /api/deviations/{key}/decisions       accept/reject a review decision
    DELETE /api/deviations/{key}/decisions       undo the latest decision
    POST   /api/deviations/{key}/jobs            enqueue one SUBMIT job (202)
    GET    /api/deviations/history               durable accepted-deviation snapshots
    GET    /api/lms2-approvals                   LMS2 contract approval queue
    POST   /api/lms2-approvals                   paste links, queue approvals (202)
    GET    /api/lms2-approvals/history           durable approval audit snapshots
    GET    /api/jobs                             filtered, sorted job page
    GET    /api/jobs/{id}                        one job with logs
    GET    /api/jobs/{id}/logs                   job logs
    DELETE /api/jobs/{id}                        cancel a queued/running job
    GET    /api/sessions                         session snapshot status + login state
    POST   /api/sessions                         open headful manual login; 202
    DELETE /api/sessions                         clear the saved snapshot
    GET    /api/syncs?workflow=…                 latest watcher refresh
    POST   /api/syncs?workflow=…                 request an immediate refresh; 202
    GET    /api/workers                          queue/concurrency state
    PATCH  /api/workers                          change concurrency
    GET    /api/version                          running version
    GET    /api/updates                          version + latest release + check state
    GET    /api/updates/releases                 newest five releases for the picker
    POST   /api/updates/checks                   force a GitHub check now
    POST   /api/updates/installations            install a release and restart; 202

## Releasing

The tag *is* the version — nothing in the source tree carries it. Merge to `main`, then:

    git tag v0.3.1 && git push origin v0.3.1

The `release` workflow refuses a tag that is not `vX.Y.Z` or not on `main`, runs the gates
(`unittest`, `mypy --strict`, `ruff`, frontend tests + build), stamps the tag into
`app/__init__.py` inside the build, verifies the wheel carries it, and publishes the wheel,
`SHA256SUMS.txt` and `bottled-lightning-launchers.zip` on the GitHub release. That release is what
the launcher installs and what the in-app update installs from.

Never delete or move a published tag — cut a new patch tag instead. `app/__init__.py` keeps the
`0.0.0.dev0` placeholder: a source checkout is always a dev version.

## Session lifecycle

Salesforce `sid` cookies are session-only, so a storage-state snapshot is taken
right after each manual login, stored in the `sessions` table, and injected on
every headless run. When the server-side session expires (org inactivity
timeout), jobs park in `blocked_auth` and resume after the next manual login.

## Roadmap

- Scheduled jobs (launchd/cron hitting /api/deviations/{key}/jobs)
- Snapshot history + diff reports (what changed since last run)
- Additional columns (opportunity, branch, approval date)
- Admin-track migration: replace UI automation with OAuth JWT calls once a
  Connected App is granted
