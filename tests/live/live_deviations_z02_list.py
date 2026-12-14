"""Live, read-only specs for the deviations_z02 list view.

Live specs use the ``live_*.py`` filename convention so the normal suite
(``python -m unittest discover -s tests``, pattern ``test*.py``) never discovers them.
Run this module directly, or from a folder-wide live run:

    python -m unittest tests.live.live_deviations_z02_list -v
    python -m unittest discover -s tests/live -p "live_*.py" -v

To watch and step through every Playwright action, open this file in VS Code and press
F5, then pick a **Live: … (current file)** configuration (``PWDEBUG=1``). The Inspector
opens headed, pauses before each action, highlights the element being acted on, and
offers **Pick Locator** plus a live-editable locator field that highlights matching
elements. The Testing sidebar's play button does *not* set ``PWDEBUG``; the launch
configs are the "watch it" path.

For locator work on a fully rendered page use **Live: pick locators (current file)**
(``SF_LOCATORS=1``): it stops once the list view is open, with the Inspector overlay
ready, without stepping through every action first.

Every run records a trace to ``data/traces/``; open it with
``playwright show-trace <file>`` to replay each action with DOM snapshots, network,
console and locator details.

The tests are skipped when this machine has no saved session, so CI stays green. They
use a throwaway Chromium profile (under a temp directory) and read the session from the
real ``data/app.db``, so they can run while the app is open.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from contextlib import suppress
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import ClassVar

from app.config import Settings, load_settings
from app.core.list_view import ListSample, ListViewSpec
from app.core.repo.sessions import SessionRepository
from app.db.connection import Database
from app.salesforce.list_page import ListPage
from app.salesforce.runtime import BrowserRuntime
from app.salesforce.session import SessionProvider
from app.salesforce.urls import list_view_url
from app.workflows.deviations_z02 import LIST_FILTER, LIST_OBJECT_API, LIST_PATTERN

_SAFE_KEY = f"^{LIST_PATTERN}$"


class DeviationsZ02ListLiveTest(unittest.TestCase):
    """
    Read the workflow's real list view once and check the sample the app relies on.

    Example:
        sample = runtime.run(test._read_sample)     # header=16 rows=16 valid=True
        len(sample.rows) == sample.header_total     # True
    """

    settings: ClassVar[Settings]
    """Real settings (session database) with an isolated profile directory."""

    database: ClassVar[Database]
    """The real app database, opened read/write so the session repository works."""

    session: ClassVar[SessionProvider]
    """The saved Salesforce session injected into the browser at launch."""

    runtime: ClassVar[BrowserRuntime]
    """The production browser runtime, headed, stopped after the class."""

    profile_dir: ClassVar[Path]
    """Throwaway data directory so the browser profile never fights a running app."""

    trace_path: ClassVar[Path]
    """Where this run's Playwright trace is written once the class finishes."""

    @classmethod
    def setUpClass(cls) -> None:
        """
        Start the headed browser and trace, or skip when no session is stored.

        The temp ``profile_dir`` keeps ``sf_profile_worker`` free; the real ``db_path``
        still supplies the session snapshot and the workflow's items.
        """
        cls.profile_dir = Path(tempfile.mkdtemp(prefix="bl-live-profile-"))
        cls.settings = replace(load_settings(), headless=False, data_dir=cls.profile_dir)
        cls.database = Database(cls.settings.db_path)
        cls.database.migrate()
        cls.session = SessionProvider(SessionRepository(cls.database), cls.settings)
        if cls.session.snapshot is None:
            cls.database.close()
            shutil.rmtree(cls.profile_dir, ignore_errors=True)
            raise unittest.SkipTest(
                "no saved session — run: python -m app.salesforce.login"
            )

        trace_dir = load_settings().data_dir / "traces"
        trace_dir.mkdir(parents=True, exist_ok=True)
        cls.trace_path = trace_dir / f"live-list-{datetime.now():%Y%m%d-%H%M%S}.zip"

        cls.runtime = BrowserRuntime(cls.settings, cls.session)
        cls.runtime.start()
        cls.runtime.run(cls._start_trace)

    @classmethod
    def tearDownClass(cls) -> None:
        """Stop the trace, close the browser and remove the temp profile."""
        with suppress(Exception):
            cls.runtime.run(cls._stop_trace)
        cls.runtime.stop()
        cls.database.close()
        shutil.rmtree(cls.profile_dir, ignore_errors=True)
        print(
            f"\ntrace: {cls.trace_path}\nopen:  playwright show-trace {cls.trace_path}"
        )

    @classmethod
    async def _start_trace(cls) -> None:
        """Start tracing every action, screenshot and DOM snapshot."""
        await cls.runtime.context.tracing.start(
            screenshots=True, snapshots=True, sources=True
        )

    @classmethod
    async def _stop_trace(cls) -> None:
        """Write the trace archive next to the run's other artifacts."""
        await cls.runtime.context.tracing.stop(path=str(cls.trace_path))

    def test_list_view_sample(self) -> None:
        """The sample is valid, matches the header total and holds only real keys."""
        sample = self.runtime.run(self._read_sample)

        print(
            f"\nlist: header={sample.header_total} rows={len(sample.rows)} "
            f"valid={sample.valid}"
        )
        for row in sample.rows[:5]:
            print(f"  {row.key}  approved={row.approved_at}")

        self.assertIsNotNone(sample.header_total)
        self.assertGreater(sample.header_total or 0, 0)
        self.assertEqual(len(sample.rows), sample.header_total)
        self.assertTrue(sample.valid)
        for row in sample.rows:
            self.assertRegex(row.key, _SAFE_KEY)

    def test_explore_locators(self) -> None:
        """
        Open the list view and pause for the Inspector when asked to.

        Run the **Live: pick locators (pause)** config (``SF_LOCATORS=1``) to stop on a
        fully rendered list and use Pick Locator / the locator field. The **Live:
        Inspector** config (``PWDEBUG=1``) pauses before every action instead. Running
        this from the Testing sidebar play button sets neither, so it only proves the
        list view opened.
        """
        self.runtime.run(self._explore)

    async def _read_sample(self) -> ListSample:
        """Open the list view, read one sample and close the tab."""
        list_page = await self._open_list()
        try:
            return await list_page.read()
        finally:
            await list_page.close()

    async def _explore(self) -> None:
        """Open the list view and hand a rendered page to the Inspector.

        ``page.pause()`` opens the Inspector overlay on its own (the class always runs
        headed), so this works without ``PWDEBUG``. It is opt-in via ``SF_LOCATORS=1``
        so a normal suite run never blocks, and it also pauses when the whole run is in
        Inspector mode.
        """
        list_page = await self._open_list()
        try:
            if os.environ.get("PWDEBUG") or os.environ.get("SF_LOCATORS"):
                await list_page.page.pause()
        finally:
            await list_page.close()

    async def _open_list(self) -> ListPage:
        """Open an authenticated tab on the workflow's list view."""
        context = self.runtime.context
        page = await context.new_page()
        list_page = ListPage(
            context,
            page,
            ListViewSpec(
                url=list_view_url(
                    self.settings.org_base, LIST_OBJECT_API, LIST_FILTER
                ),
                pattern=LIST_PATTERN,
            ),
            self.settings.timeouts,
        )
        try:
            await self.session.ensure(page)
            await list_page.open()
        except BaseException:
            await list_page.close()
            raise
        return list_page


if __name__ == "__main__":
    unittest.main()
