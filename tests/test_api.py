"""API services, DTO aliasing and the route table (no HTTP client needed)."""

from __future__ import annotations

import asyncio
import time
import unittest
from unittest import mock
from collections.abc import Callable, Coroutine, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

from fastapi.testclient import TestClient

from app import config, updater
from app.api.app import create_app
from app.api.errors import ApiError
from app.api.schemas import (
    ItemRowView,
    JobLogsView,
    JobsPageView,
    NetworkView,
    QueueView,
    ReleaseView,
    SessionView,
    SettingsView,
    SyncView,
    UpdateStatusView,
)
from app.api.services import (
    AdminService,
    WorkItemService,
    settings_view,
    workflow_view,
)
from app.config import NetworkProfile, Settings, SubmissionTimeouts, TimeoutPolicy
from app.core.list_view import ListRow, ListSample
from app.core.models import PageRef, utcnow
from app.core.registry import WorkflowRegistry
from app.core.repo.approved_history import ApprovedHistoryRepository
from app.core.repo.decisions import DecisionRepository
from app.core.repo.edits import EditRepository
from app.core.repo.jobs import JobRepository
from app.core.repo.refs import PageRefRepository
from app.core.repo.sessions import SessionRepository
from app.core.repo.sync_runs import SyncRunRepository
from app.core.status import RefState, WorkItemStatus
from app.core.workflow import Workflow
from app.devtools.db import DevDbService
from app.jobs.auth import AuthGate
from app.jobs.dispatcher import Dispatcher
from app.jobs.worker import Worker
from app.maintenance import PurgeService
from app.pipeline.closure import ClosureResolver
from app.pipeline.reconciler import Reconciler
from app.pipeline.watcher import ListWatcher
from app.salesforce.runtime import BrowserRuntime
from app.salesforce.session import SessionProvider
from app.workflows.deviations_z02 import build_workflow
from tests.support import DbTestCase

WORKFLOW = "deviations_z02"
KEY = "Deviation-03112026-486382"


def settings_for(root: Path) -> Settings:
    """Settings pointing at a temp data dir (only paths matter here)."""
    return Settings(
        org_base="https://example",
        data_dir=root,
        db_path=root / "app.db",
        workers=3,
        refresh_interval_s=30.0,
        timeouts=TimeoutPolicy(),
        login_wait_s=1,
        headless=True,
    )


class ApiTestCase(DbTestCase):
    def build(
        self, *, paused: bool = False
    ) -> tuple[WorkItemService, WorkflowRegistry, Workflow, JobRepository, EditRepository]:
        deps = self.deps()
        workflow = build_workflow(settings_for(self.tmp_path), deps)
        registry = WorkflowRegistry()
        registry.register(workflow)
        jobs = JobRepository(self.db)
        edits = EditRepository(self.db)
        service = WorkItemService(
            registry,
            deps.items,
            deps.fields,
            deps.attributes,
            deps.refs,
            edits,
            DecisionRepository(self.db),
            jobs,
            deps.events,
            lambda: paused,
            ApprovedHistoryRepository(self.db),
        )
        return service, registry, workflow, jobs, edits

    def make_ready_item(self) -> Workflow:
        _service, _registry, workflow, _jobs, _edits = self.build()
        deps = self.deps()
        deps.items.create_present(
            WORKFLOW,
            ListRow(key=KEY, href=f"/lightning/r/a2f/{KEY}/view", columns={}, approved_at="4/11"),
            utcnow(),
        )
        deps.items.transition(WORKFLOW, KEY, WorkItemStatus.EXTRACTING)
        deps.items.transition(WORKFLOW, KEY, WorkItemStatus.READY, extracted_at=utcnow())
        deps.fields.set_extracted(WORKFLOW, KEY, {"loan_amount": "1300000", "tenure": "240"})
        return workflow

    def add_refs(self) -> None:
        """Give the fixture item all five object links."""
        PageRefRepository(self.db).replace(
            WORKFLOW,
            KEY,
            [
                PageRef(WORKFLOW, KEY, "opportunity", "Opportunity 1", "https://e/opp"),
                PageRef(WORKFLOW, KEY, "cl_contract", "LAI-00533155", "https://e/cl"),
                PageRef(WORKFLOW, KEY, "collateral", "CJID-0000280688", "https://e/coll"),
                PageRef(
                    WORKFLOW, KEY, "lms2_cl_contract", "LAI-00533155", "https://e/lm-cl"
                ),
                PageRef(
                    WORKFLOW, KEY, "lms2_collateral", "CJID-0000280688", "https://e/lm-coll"
                ),
            ],
        )


class ServiceTests(ApiTestCase):
    def test_workflow_view_uses_camel_case_aliases(self) -> None:
        _service, _registry, workflow, _jobs, _edits = self.build()
        payload = workflow_view(workflow).model_dump(by_alias=True)
        self.assertIn("listUrl", payload)
        field = payload["fields"][0]
        self.assertIn("valueType", field)
        self.assertEqual(field["required"], False)

    def test_list_items_includes_every_catalogue_field(self) -> None:
        self.make_ready_item()
        service, _registry, _workflow, _jobs, _edits = self.build()
        page = service.list_items(WORKFLOW)
        self.assertEqual(page.total, 1)
        row = page.rows[0]
        self.assertEqual(
            set(row.fields),
            {"loan_amount", "property_value", "tenure", "roi", "emi_incl_hffc"},
        )
        self.assertEqual(row.fields["loan_amount"].extracted, "1300000")
        self.assertIsNone(row.fields["property_value"].extracted)

    def test_patch_normalises_and_moves_to_editing(self) -> None:
        self.make_ready_item()
        service, _registry, _workflow, _jobs, _edits = self.build()
        detail = service.patch_fields(WORKFLOW, KEY, {"loan_amount": "25,50,000"})
        self.assertEqual(detail.fields["loan_amount"].proposed, "2550000")
        self.assertEqual(detail.status, "editing")

    def test_patch_empty_string_means_no_update(self) -> None:
        """Clearing an input discards the proposal instead of writing an empty value."""
        self.make_ready_item()
        service, _registry, _workflow, _jobs, _edits = self.build()
        service.patch_fields(WORKFLOW, KEY, {"loan_amount": "25,50,000"})
        detail = service.patch_fields(WORKFLOW, KEY, {"loan_amount": ""})
        self.assertIsNone(detail.fields["loan_amount"].proposed)

    def test_patch_rejects_unparseable_values(self) -> None:
        self.make_ready_item()
        service, _registry, _workflow, _jobs, _edits = self.build()
        with self.assertRaises(ApiError) as caught:
            service.patch_fields(WORKFLOW, KEY, {"loan_amount": "not money"})
        self.assertEqual(caught.exception.status_code, 422)
        self.assertEqual(caught.exception.code, "invalid_value")

    def test_patch_rejects_unknown_fields(self) -> None:
        self.make_ready_item()
        service, _registry, _workflow, _jobs, _edits = self.build()
        with self.assertRaises(ApiError) as caught:
            service.patch_fields(WORKFLOW, KEY, {"nope": "1"})
        self.assertEqual(caught.exception.code, "unknown_field")

    def test_patch_requires_an_editable_status(self) -> None:
        service, _registry, _workflow, _jobs, _edits = self.build()
        deps = self.deps()
        deps.items.create_present(
            WORKFLOW,
            ListRow(key=KEY, href=f"/lightning/r/a2f/{KEY}/view", columns={}, approved_at=None),
            utcnow(),
        )
        with self.assertRaises(ApiError) as caught:
            service.patch_fields(WORKFLOW, KEY, {"tenure": "240"})
        self.assertEqual(caught.exception.status_code, 409)

    def test_patch_recovers_a_needs_review_item(self) -> None:
        """A failed submission can be corrected: needs_review -> ready -> editing."""
        self.make_ready_item()
        service, _registry, _workflow, _jobs, _edits = self.build()
        self.deps().items.transition(WORKFLOW, KEY, WorkItemStatus.NEEDS_REVIEW)
        detail = service.patch_fields(WORKFLOW, KEY, {"tenure": "240"})
        self.assertEqual(detail.status, "editing")
        self.assertEqual(detail.fields["tenure"].proposed, "240")

    def test_discard_returns_to_ready(self) -> None:
        self.make_ready_item()
        service, _registry, _workflow, _jobs, _edits = self.build()
        service.patch_fields(WORKFLOW, KEY, {"tenure": "300"})
        detail = service.discard_fields(WORKFLOW, KEY)
        self.assertEqual(detail.status, "ready")
        self.assertIsNone(detail.fields["tenure"].proposed)

    def test_accept_records_a_reversible_decision(self) -> None:
        """Accept is local and leaves the pipeline status alone (FR-10.2)."""
        self.make_ready_item()
        service, _registry, _workflow, _jobs, _edits = self.build()

        detail = service.decide(WORKFLOW, KEY, "accept")
        decision = detail.decision
        self.assertIsNotNone(decision)
        assert decision is not None
        self.assertEqual(decision.decision, "accept")
        self.assertEqual(detail.status, "ready")
        self.assertEqual(len(detail.decisions), 1)

        accepted = service.list_items(WORKFLOW, decision="accept")
        self.assertEqual(accepted.total, 1)
        row_decision = accepted.rows[0].decision
        self.assertIsNotNone(row_decision)
        assert row_decision is not None
        self.assertEqual(row_decision.decision, "accept")

        undone = service.undo_decision(WORKFLOW, KEY)
        self.assertIsNone(undone.decision)
        # The undone decision stays in the audit trail; only PENDING is hidden.
        self.assertEqual([row.decision for row in undone.decisions], ["accept"])
        self.assertEqual(service.list_items(WORKFLOW, decision="accept").total, 0)
        self.assertEqual(service.list_items(WORKFLOW, decision="undecided").total, 1)

    def test_reject_keeps_the_reason(self) -> None:
        """A reject note is stored and visible on the decision."""
        self.make_ready_item()
        service, _registry, _workflow, _jobs, _edits = self.build()
        detail = service.decide(WORKFLOW, KEY, "reject", "  EMI does not match  ")
        decision = detail.decision
        self.assertIsNotNone(decision)
        assert decision is not None
        self.assertEqual(decision.decision, "reject")
        self.assertEqual(decision.reason, "EMI does not match")
        self.assertEqual(service.list_items(WORKFLOW, decision="reject").total, 1)
        self.assertEqual(service.list_items(WORKFLOW, decision="undecided").total, 0)

    def test_decide_rejects_unknown_and_pending_kinds(self) -> None:
        """Only accept/reject are decisions; pending is the internal undo marker."""
        self.make_ready_item()
        service, _registry, _workflow, _jobs, _edits = self.build()
        for value in ("maybe", "pending"):
            with self.assertRaises(ApiError) as caught:
                service.decide(WORKFLOW, KEY, value)
            self.assertEqual(caught.exception.code, "invalid_decision")

    def test_decide_requires_a_decidable_status(self) -> None:
        """An in-flight item cannot be accepted or rejected."""
        self.make_ready_item()
        service, _registry, _workflow, _jobs, _edits = self.build()
        self.deps().items.transition(WORKFLOW, KEY, WorkItemStatus.SUBMITTING)
        with self.assertRaises(ApiError) as caught:
            service.decide(WORKFLOW, KEY, "accept")
        self.assertEqual(caught.exception.status_code, 409)

    def test_undo_without_a_decision_conflicts(self) -> None:
        """Undo is explicit: there is nothing to undo on an undecided item."""
        self.make_ready_item()
        service, _registry, _workflow, _jobs, _edits = self.build()
        with self.assertRaises(ApiError) as caught:
            service.undo_decision(WORKFLOW, KEY)
        self.assertEqual(caught.exception.code, "no_decision")

    def test_list_filters_by_several_statuses(self) -> None:
        """The deck asks for ready/editing/needs_review in one request."""
        self.make_ready_item()
        service, _registry, _workflow, _jobs, _edits = self.build()
        page = service.list_items(WORKFLOW, statuses=["ready", "needs_review"])
        self.assertEqual(page.total, 1)
        self.assertEqual(service.list_items(WORKFLOW, statuses=["present"]).total, 0)

    def test_list_rejects_an_unknown_decision_filter(self) -> None:
        """A bad filter is a 422, not silently ignored."""
        service, _registry, _workflow, _jobs, _edits = self.build()
        with self.assertRaises(ApiError) as caught:
            service.list_items(WORKFLOW, decision="maybe")
        self.assertEqual(caught.exception.code, "invalid_decision")

    def test_submit_requires_a_proposal(self) -> None:
        self.make_ready_item()
        self.add_refs()
        service, _registry, _workflow, _jobs, _edits = self.build()
        with self.assertRaises(ApiError) as caught:
            service.submit(WORKFLOW, KEY)
        self.assertEqual(caught.exception.code, "nothing_to_submit")

    def test_submit_ignores_empty_proposals(self) -> None:
        """An empty field is not a proposal, so there is nothing to submit."""
        self.make_ready_item()
        self.add_refs()
        service, _registry, _workflow, _jobs, _edits = self.build()
        service.patch_fields(WORKFLOW, KEY, {"tenure": ""})
        with self.assertRaises(ApiError) as caught:
            service.submit(WORKFLOW, KEY)
        self.assertEqual(caught.exception.code, "nothing_to_submit")

    def test_submit_enqueues_one_job_and_marks_submitting(self) -> None:
        self.make_ready_item()
        self.add_refs()
        service, _registry, _workflow, _jobs, _edits = self.build()
        service.patch_fields(WORKFLOW, KEY, {"tenure": "300"})
        job = service.submit(WORKFLOW, KEY)
        self.assertEqual(job.kind, "submit")
        self.assertEqual(job.status, "queued")
        item = self.deps().items.require(WORKFLOW, KEY)
        self.assertIs(item.status, WorkItemStatus.SUBMITTING)

        with self.assertRaises(ApiError) as caught:
            service.submit(WORKFLOW, KEY)
        self.assertEqual(caught.exception.status_code, 409)

    def test_submit_is_blocked_while_paused(self) -> None:
        self.make_ready_item()
        self.add_refs()
        service, _registry, _workflow, _jobs, _edits = self.build(paused=True)
        service.patch_fields(WORKFLOW, KEY, {"tenure": "300"})
        with self.assertRaises(ApiError) as caught:
            service.submit(WORKFLOW, KEY)
        self.assertEqual(caught.exception.code, "login_required")

    def test_submit_refuses_incomplete_links(self) -> None:
        """A submission cannot start while a required page link is unusable."""
        self.make_ready_item()
        self.add_refs()
        self.deps().refs.replace(
            WORKFLOW,
            KEY,
            [
                PageRef(
                    WORKFLOW,
                    KEY,
                    "collateral",
                    "",
                    "",
                    state=RefState.ABSENT,
                    reason="No collateral attached to this opportunity",
                ),
                PageRef(WORKFLOW, KEY, "opportunity", "O", "https://e/opp"),
                PageRef(WORKFLOW, KEY, "cl_contract", "C", "https://e/cl"),
                PageRef(WORKFLOW, KEY, "lms2_cl_contract", "L", "https://e/lm-cl"),
                PageRef(WORKFLOW, KEY, "lms2_collateral", "L", "https://e/lm-coll"),
            ],
        )
        service, _registry, _workflow, _jobs, _edits = self.build()
        service.patch_fields(WORKFLOW, KEY, {"tenure": "300"})

        with self.assertRaises(ApiError) as caught:
            service.submit(WORKFLOW, KEY)

        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(caught.exception.code, "extraction_incomplete")
        self.assertIn("No collateral attached", caught.exception.detail)
        # patch_fields moved the item to `editing`; the refusal changes nothing.
        self.assertIs(
            self.deps().items.require(WORKFLOW, KEY).status, WorkItemStatus.EDITING
        )


class ExtractionRetryTests(ApiTestCase):
    """The only path that re-runs extraction: an operator-initiated retry."""

    def _needs_review(
        self, *, keep_marker: bool = False, complete: bool = False
    ) -> None:
        """Create an item in ``NEEDS_REVIEW`` with the requested link/marker state."""
        self.make_ready_item()
        refs = [
            PageRef(WORKFLOW, KEY, "opportunity", "O", "https://e/opp"),
            PageRef(WORKFLOW, KEY, "cl_contract", "C", "https://e/cl"),
            PageRef(WORKFLOW, KEY, "lms2_cl_contract", "L", "https://e/lm-cl"),
            PageRef(WORKFLOW, KEY, "lms2_collateral", "L", "https://e/lm-coll"),
        ]
        if complete:
            refs.append(
                PageRef(WORKFLOW, KEY, "collateral", "K", "https://e/coll")
            )
        else:
            refs.append(
                PageRef(
                    WORKFLOW,
                    KEY,
                    "collateral",
                    "",
                    "",
                    state=RefState.UNRESOLVED,
                    reason="Couldn't open the collateral list",
                )
            )
        self.deps().refs.replace(WORKFLOW, KEY, refs)
        self.deps().items.transition(
            WORKFLOW, KEY, WorkItemStatus.NEEDS_REVIEW, reason="Couldn't open the collateral list"
        )
        if not keep_marker:
            self.deps().items.reset_extraction(WORKFLOW, KEY)

    def test_detail_exposes_the_missing_link_and_the_retry(self) -> None:
        """The card needs the link state, a retryable flag and the running job."""
        self._needs_review()
        service, _registry, workflow, _jobs, _edits = self.build()

        detail = service.get_item(WORKFLOW, KEY)

        self.assertTrue(detail.extraction_retryable)
        self.assertIsNone(detail.extraction_job)
        collateral = next(ref for ref in detail.refs if ref.kind == "collateral")
        self.assertEqual(collateral.state, "unresolved")
        self.assertEqual(collateral.reason, "Couldn't open the collateral list")
        self.assertEqual(
            [ref.kind for ref in detail.refs],
            [declared.kind for declared in workflow.ref_kinds],
        )

    def test_retry_enqueues_one_extraction_and_keeps_the_status(self) -> None:
        """The item stays needs_review while queued so the card can show progress."""
        self._needs_review()
        service, _registry, _workflow, jobs, _edits = self.build()
        before = self.deps().items.require(WORKFLOW, KEY).last_seen

        job = service.retry_extraction(WORKFLOW, KEY)

        self.assertEqual(job.kind, "extract")
        self.assertEqual(job.status, "queued")
        item = self.deps().items.require(WORKFLOW, KEY)
        self.assertIs(item.status, WorkItemStatus.NEEDS_REVIEW)
        self.assertGreater(item.last_seen, before)
        detail = service.get_item(WORKFLOW, KEY)
        self.assertIsNotNone(detail.extraction_job)
        assert detail.extraction_job is not None
        self.assertEqual(detail.extraction_job.id, job.id)
        active = jobs.active_for(WORKFLOW, KEY)
        assert active is not None
        self.assertEqual(active.id, job.id)

    def test_retry_is_refused_while_a_job_is_active(self) -> None:
        """A second click must not queue a second extraction."""
        self._needs_review()
        service, _registry, _workflow, _jobs, _edits = self.build()
        service.retry_extraction(WORKFLOW, KEY)

        with self.assertRaises(ApiError) as caught:
            service.retry_extraction(WORKFLOW, KEY)

        self.assertEqual(caught.exception.code, "job_active")

    def test_retry_requires_needs_review(self) -> None:
        """A ready item is never re-extracted behind the operator's back."""
        self.make_ready_item()
        self.add_refs()
        service, _registry, _workflow, _jobs, _edits = self.build()

        with self.assertRaises(ApiError) as caught:
            service.retry_extraction(WORKFLOW, KEY)

        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(caught.exception.code, "extraction_not_retryable")

    def test_retry_refuses_a_complete_extraction(self) -> None:
        """Nothing to retry when every link resolved and the marker is set."""
        self._needs_review(complete=True, keep_marker=True)
        service, _registry, _workflow, _jobs, _edits = self.build()

        with self.assertRaises(ApiError) as caught:
            service.retry_extraction(WORKFLOW, KEY)

        self.assertEqual(caught.exception.code, "extraction_complete")

    def test_retry_clears_the_extraction_marker(self) -> None:
        """A legacy row already stamped as extracted must actually run again."""
        self._needs_review(keep_marker=True)
        service, _registry, _workflow, _jobs, _edits = self.build()

        service.retry_extraction(WORKFLOW, KEY)

        item = self.deps().items.require(WORKFLOW, KEY)
        self.assertIsNone(item.extracted_at)

    def test_retry_route_returns_202(self) -> None:
        """The HTTP surface is a sub-resource collection with the job as its body."""
        self._needs_review()
        service, registry, _workflow, _jobs, _edits = self.build()
        client = TestClient(create_app(registry, service, _FakeAdmin()))

        response = client.post(f"/api/deviations/{KEY}/extractions")
        missing = client.post("/api/deviations/Nope/extractions")

        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["kind"], "extract")
        self.assertEqual(missing.status_code, 404)

    def test_unknown_workflow_and_item_are_404(self) -> None:
        service, _registry, _workflow, _jobs, _edits = self.build()
        with self.assertRaises(ApiError) as caught:
            service.list_items("nope")
        self.assertEqual(caught.exception.status_code, 404)
        with self.assertRaises(ApiError) as caught_item:
            service.get_item(WORKFLOW, "nope")
        self.assertEqual(caught_item.exception.status_code, 404)

    def test_invalid_status_filter_is_422(self) -> None:
        service, _registry, _workflow, _jobs, _edits = self.build()
        with self.assertRaises(ApiError) as caught:
            service.list_items(WORKFLOW, statuses=["bogus"])
        self.assertEqual(caught.exception.status_code, 422)


class _FakeAdmin:
    """AdminPort stub: the API tests only need the read shapes."""

    def __init__(self) -> None:
        """Start on the default network profile with no install requested yet."""
        self._profile = NetworkProfile.DEFAULT
        self.installed_tag: str | None = None

    def settings(self) -> SettingsView:
        """The current profile and its presets, built like the real service."""
        return settings_view(SubmissionTimeouts.for_profile(self._profile))

    def save_settings(self, profile: NetworkProfile) -> SettingsView:
        """Record the profile the route asked for."""
        self._profile = profile
        return self.settings()

    def session(self) -> SessionView:
        return SessionView(state="valid", paused=False, cookies=34, saved_at=None, last_event=None)

    def login(self) -> SessionView:
        return self.session()

    def logout(self) -> None:
        return None

    def latest_sync(self, workflow: str) -> SyncView | None:
        return SyncView(
            workflow=workflow,
            captured_at=datetime.now(UTC),
            header_total=7,
            rows_read=7,
            valid=True,
            warning=None,
            added=0,
            updated=7,
            closed=0,
        )

    def request_sync(self, workflow: str) -> None:
        return None

    def queue(self) -> QueueView:
        return QueueView(concurrency=3, in_flight=0, paused=False, counts={"queued": 1})

    def set_concurrency(self, concurrency: int) -> QueueView:
        return self.queue()

    def network(self) -> NetworkView:
        """Fixed LAN view for the network endpoint test."""
        return NetworkView(
            host="0.0.0.0",
            port=8765,
            lan_ip="192.168.1.42",
            lan_url="http://192.168.1.42:8765",
            local_url="http://127.0.0.1:8765",
            lan_enabled=True,
        )

    def update_status(self) -> UpdateStatusView:
        """No update pending in API tests."""
        return UpdateStatusView(status="up-to-date", update_available=False)

    def list_releases(self) -> list[ReleaseView]:
        """Two releases: the running one and the one before it."""
        return [
            ReleaseView(
                tag="v0.5.6",
                published_at=datetime.now(UTC),
                installed=True,
            ),
            ReleaseView(tag="v0.5.5", published_at=None, installed=False),
        ]

    def install_update(self, tag: str | None = None) -> UpdateStatusView:
        """Record the requested tag; the install itself is covered elsewhere."""
        self.installed_tag = tag
        return UpdateStatusView(status="installing", update_available=True, latest=tag)

    def jobs(
        self,
        workflow: str | None = None,
        kind: Sequence[str] | None = None,
        status: Sequence[str] | None = None,
        phase: Sequence[str] | None = None,
        status_text: str | None = None,
        kind_text: str | None = None,
        phase_text: str | None = None,
        item: str | None = None,
        item_in: Sequence[str] | None = None,
        job_id: str | None = None,
        id_in: Sequence[str] | None = None,
        error: str | None = None,
        error_in: Sequence[str] | None = None,
        started_after: str | None = None,
        started_before: str | None = None,
        duration_min_ms: int | None = None,
        duration_max_ms: int | None = None,
        sort: str = "id",
        order: str = "desc",
        limit: int = 25,
        offset: int = 0,
    ) -> JobsPageView:
        return JobsPageView(count=0, total=0, rows=[])

    def job_logs(self, job_id: int) -> JobLogsView:
        raise ApiError(404, "unknown job", "unknown_job")

    def cancel_job(self, job_id: int) -> None:
        raise ApiError(409, "not queued", "job_not_queued")


class HistoryServiceTests(ApiTestCase):
    """The History read model is independent from current item deletion."""

    def test_accept_writes_snapshot_and_history_survives_deletion(self) -> None:
        """History returns the accept snapshot even after work_items is emptied."""
        self.make_ready_item()
        service, _registry, _workflow, _jobs, _edits = self.build()
        service.decide(WORKFLOW, KEY, "accept")

        page = service.list_history(WORKFLOW)
        self.assertEqual(page.total, 1)
        self.assertEqual(page.rows[0].key, KEY)
        assert page.rows[0].decision is not None
        self.assertEqual(page.rows[0].decision.decision, "accept")

        conn = self.db.connect()
        for table in ("work_item_fields", "item_decisions", "work_items"):
            conn.execute(f"DELETE FROM {table}")
        conn.commit()

        detail = service.get_history_item(WORKFLOW, KEY)
        self.assertEqual(detail.key, KEY)
        self.assertEqual(detail.status, "ready")
        self.assertEqual(detail.fields["loan_amount"].extracted, "1300000")

    def test_submit_refreshes_the_snapshot_with_edit_audit(self) -> None:
        """The edit audit written at submit time reaches the history detail."""
        self.make_ready_item()
        self.add_refs()
        service, _registry, _workflow, _jobs, _edits = self.build()
        service.patch_fields(WORKFLOW, KEY, {"loan_amount": "25,50,000"})
        service.decide(WORKFLOW, KEY, "accept")
        service.submit(WORKFLOW, KEY)

        detail = service.get_history_item(WORKFLOW, KEY)
        self.assertEqual(detail.status, "submitting")
        self.assertEqual(len(detail.edits), 1)
        self.assertEqual(detail.edits[0].new_value, "2550000")

    def test_history_endpoint_returns_snapshot(self) -> None:
        """The HTTP history routes return the same shapes as the current item routes."""
        self.make_ready_item()
        service, registry, _workflow, _jobs, _edits = self.build()
        service.decide(WORKFLOW, KEY, "accept")
        client = TestClient(create_app(registry, service, _FakeAdmin()))

        page = client.get(f"/api/deviations/history?key={KEY}")
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.json()["total"], 1)
        filtered = client.get(
            "/api/deviations/history?status=ready&field=loan_amount:1300000"
        )
        self.assertEqual(filtered.status_code, 200)
        self.assertEqual(filtered.json()["total"], 1)
        miss = client.get("/api/deviations/history?status=closed")
        self.assertEqual(miss.status_code, 200)
        self.assertEqual(miss.json()["total"], 0)
        invalid = client.get("/api/deviations/history?field=bad")
        self.assertEqual(invalid.status_code, 422)
        detail = client.get(f"/api/deviations/history/{KEY}")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["decision"]["decision"], "accept")
        ready = client.get("/api/deviations?status=ready")
        self.assertEqual(ready.status_code, 200)
        self.assertEqual(ready.json()["total"], 1)
        closed = client.get("/api/deviations?status=closed")
        self.assertEqual(closed.json()["total"], 0)

    def test_history_rows_carry_refs_and_ref_filters(self) -> None:
        """The history page returns the five links and filters on their names."""
        self.make_ready_item()
        self.add_refs()
        service, registry, _workflow, _jobs, _edits = self.build()
        service.decide(WORKFLOW, KEY, "accept")
        client = TestClient(create_app(registry, service, _FakeAdmin()))

        page = client.get("/api/deviations/history", params={"key": KEY})
        self.assertEqual(page.status_code, 200)
        row = page.json()["rows"][0]
        self.assertEqual(
            [ref["kind"] for ref in row["refs"]],
            [
                "opportunity",
                "cl_contract",
                "collateral",
                "lms2_cl_contract",
                "lms2_collateral",
            ],
        )
        self.assertEqual(row["refs"][2]["name"], "CJID-0000280688")

        exact = client.get(
            "/api/deviations/history", params={"ref": "collateral:CJID-0000280688"}
        )
        self.assertEqual(exact.json()["total"], 1)
        contains = client.get(
            "/api/deviations/history", params={"ref_text": "opportunity:Opportunity"}
        )
        self.assertEqual(contains.json()["total"], 1)
        wrong_kind = client.get(
            "/api/deviations/history", params={"ref": "collateral:Opportunity 1"}
        )
        self.assertEqual(wrong_kind.json()["total"], 0)
        invalid = client.get("/api/deviations/history", params={"ref": "bad"})
        self.assertEqual(invalid.status_code, 422)

    def test_network_endpoint_reports_the_lan_url(self) -> None:
        """The home page reads the bind and LAN address from the API."""
        service, registry, _workflow, _jobs, _edits = self.build()
        client = TestClient(create_app(registry, service, _FakeAdmin()))

        response = client.get("/api/network")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["lanIp"], "192.168.1.42")
        self.assertEqual(body["lanUrl"], "http://192.168.1.42:8765")
        self.assertEqual(body["localUrl"], "http://127.0.0.1:8765")
        self.assertTrue(body["lanEnabled"])


class UpdateApiTests(ApiTestCase):
    """Release listing and install-by-tag routes."""

    def test_lists_releases_with_the_running_one_marked(self) -> None:
        """`GET /api/updates/releases` feeds the home-card picker."""
        service, registry, _workflow, _jobs, _edits = self.build()
        client = TestClient(create_app(registry, service, _FakeAdmin()))

        response = client.get("/api/updates/releases")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [(r["tag"], r["installed"]) for r in response.json()],
            [("v0.5.6", True), ("v0.5.5", False)],
        )

    def test_install_accepts_an_explicit_tag(self) -> None:
        """`POST /api/updates/installations` carries the chosen release to the service."""
        service, registry, _workflow, _jobs, _edits = self.build()
        admin = _FakeAdmin()
        client = TestClient(create_app(registry, service, admin))

        chosen = client.post("/api/updates/installations", json={"tag": "v0.5.5"})
        self.assertEqual(chosen.status_code, 202)
        self.assertEqual(chosen.json()["status"], "installing")
        self.assertEqual(admin.installed_tag, "v0.5.5")

        newest = client.post("/api/updates/installations")
        self.assertEqual(newest.status_code, 202)
        self.assertIsNone(admin.installed_tag)


class RouteTests(ApiTestCase):
    def test_route_table_matches_the_api_document(self) -> None:
        service, registry, _workflow, _jobs, _edits = self.build()
        app = create_app(registry, service, _FakeAdmin())
        paths = app.openapi().get("paths", {})
        for expected in [
            ("GET", "/api/workflows"),
            ("GET", "/api/deviations"),
            ("GET", "/api/deviations/history"),
            ("GET", "/api/deviations/history/{key}"),
            ("GET", "/api/deviations/{key}"),
            ("PATCH", "/api/deviations/{key}/field-values"),
            ("DELETE", "/api/deviations/{key}/field-values"),
            ("POST", "/api/deviations/{key}/jobs"),
            ("POST", "/api/deviations/{key}/extractions"),
            ("GET", "/api/sessions"),
            ("POST", "/api/sessions"),
            ("DELETE", "/api/sessions"),
            ("GET", "/api/syncs"),
            ("POST", "/api/syncs"),
            ("GET", "/api/jobs"),
            ("GET", "/api/jobs/{job_id}"),
            ("DELETE", "/api/jobs/{job_id}"),
            ("GET", "/api/workers"),
            ("PATCH", "/api/workers"),
            ("GET", "/api/updates"),
            ("GET", "/api/updates/releases"),
            ("POST", "/api/updates/installations"),
            ("GET", "/api/network"),
            ("GET", "/api/settings"),
            ("PATCH", "/api/settings"),
        ]:
            method, path = expected
            self.assertIn(path, paths, path)
            self.assertIn(method.lower(), {m.lower() for m in paths[path]}, path)

    def test_settings_routes_expose_and_switch_the_profile(self) -> None:
        """GET reports all three presets; PATCH switches the profile live."""
        service, registry, _workflow, _jobs, _edits = self.build()
        client = TestClient(create_app(registry, service, _FakeAdmin()))

        current = client.get("/api/settings")
        switched = client.patch("/api/settings", json={"profile": "slow"})
        rejected = client.patch("/api/settings", json={"profile": "turbo"})

        self.assertEqual(current.status_code, 200)
        payload = current.json()
        self.assertEqual(payload["profile"], "default")
        self.assertEqual(
            [preset["profile"] for preset in payload["presets"]],
            ["fast", "default", "slow"],
        )
        self.assertEqual(payload["presets"][1]["actionS"], 60)
        self.assertEqual(payload["presets"][1]["submissionS"], 300)
        self.assertEqual(switched.status_code, 200)
        self.assertEqual(switched.json()["profile"], "slow")
        self.assertEqual(rejected.status_code, 422)

    def test_legacy_alias_routes_are_gone(self) -> None:
        service, registry, _workflow, _jobs, _edits = self.build()
        app = create_app(registry, service, _FakeAdmin())
        paths = set(app.openapi().get("paths", {}))
        self.assertNotIn("/api/views", paths)
        self.assertNotIn("/api/views/{view_id}/run", paths)
        self.assertNotIn("/api/deviations/run", paths)
        self.assertNotIn("/api/deviations/sync", paths)

    def test_item_row_serialises_camel_case(self) -> None:
        row = ItemRowView(
            key="K",
            status="ready",
            present=True,
            epoch=1,
            record_url=None,
            approved_at=None,
            reason=None,
            fields={},
            active_job=None,
        )
        payload = row.model_dump(by_alias=True)
        self.assertIn("recordUrl", payload)
        self.assertIn("activeJob", payload)


class DevApiTests(ApiTestCase):
    """Dev DB explorer routes: hidden when disabled, read-only when enabled."""

    def _client(self, *, enabled: bool = True) -> TestClient:
        service, registry, _workflow, _jobs, _edits = self.build()
        dev = DevDbService(
            self.tmp_path / "test.db",
            enabled=enabled,
            allow_remote=True,
        )
        return TestClient(
            create_app(
                registry,
                service,
                _FakeAdmin(),
                dev,
                PurgeService(self.db),
            )
        )

    def test_disabled_hides_the_surface(self) -> None:
        response = self._client(enabled=False).get("/api/dev/db/tables")
        self.assertEqual(response.status_code, 404)

    def test_tables_and_query(self) -> None:
        self.make_ready_item()
        client = self._client()
        tables = client.get("/api/dev/db/tables")
        self.assertEqual(tables.status_code, 200)
        names = [table["name"] for table in tables.json()["tables"]]
        self.assertIn("work_items", names)
        self.assertNotIn("sessions", names)

        response = client.post(
            "/api/dev/db/queries",
            json={"sql": "SELECT item_key FROM work_items", "limit": 10},
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["columns"], ["item_key"])
        self.assertEqual(body["rows"][0][0], KEY)

    def test_purge_dry_run_then_real(self) -> None:
        """The dev purge route previews and then deletes the same rows."""
        self.make_ready_item()
        conn = self.db.connect()
        conn.execute(
            "UPDATE work_items SET first_seen = ?, last_seen = ?",
            ["2000-01-01T00:00:00+00:00", "2000-01-01T00:00:00+00:00"],
        )
        conn.commit()
        client = self._client()

        preview = client.post(
            "/api/dev/db/purges",
            json={"scope": "current", "dryRun": True},
        )
        self.assertEqual(preview.status_code, 200)
        self.assertGreater(preview.json()["total"], 0)
        still_there = client.post(
            "/api/dev/db/queries",
            json={"sql": "SELECT COUNT(*) AS n FROM work_items", "limit": 10},
        )
        self.assertEqual(still_there.json()["rows"][0][0], 1)

        real = client.post(
            "/api/dev/db/purges",
            json={"scope": "current", "dryRun": False},
        )
        self.assertEqual(real.status_code, 200)
        self.assertEqual(real.json()["deleted"], preview.json()["deleted"])
        self.assertEqual(real.json()["dryRun"], False)

    def test_purge_is_hidden_when_disabled(self) -> None:
        """The purge endpoint follows the same dev/localhost guard."""
        response = self._client(enabled=False).post(
            "/api/dev/db/purges",
            json={"scope": "history", "dryRun": True},
        )
        self.assertEqual(response.status_code, 404)

    def test_sessions_query_is_rejected(self) -> None:
        response = self._client().post(
            "/api/dev/db/queries", json={"sql": "SELECT * FROM sessions"}
        )
        self.assertEqual(response.status_code, 422)

    def test_exports_are_files(self) -> None:
        self.make_ready_item()
        client = self._client()
        csv = client.post(
            "/api/dev/db/exports",
            json={"sql": "SELECT item_key FROM work_items", "format": "csv"},
        )
        self.assertEqual(csv.status_code, 200)
        self.assertIn("text/csv", csv.headers["content-type"])
        self.assertIn(KEY, csv.text)

        workbook = client.post(
            "/api/dev/db/exports",
            json={"sql": "SELECT item_key FROM work_items", "format": "xlsx"},
        )
        self.assertEqual(workbook.status_code, 200)
        self.assertIn("spreadsheetml", workbook.headers["content-type"])


class _SyncSource:
    """``SampleSource`` stub: one empty valid sample, counting opens and reads."""

    def __init__(self) -> None:
        """Start closed with zero counters."""
        self.opens = 0
        self.calls = 0

    async def ensure_open(self) -> None:
        """Count the open; the stub is always ready."""
        self.opens += 1

    async def sample(self) -> ListSample:
        """Return an empty but valid sample (header 0, no rows)."""
        self.calls += 1
        return ListSample(captured_at=utcnow(), header_total=0, rows=())

    async def close(self) -> None:
        """Nothing to release."""
        return


class _RecordingRuntime(BrowserRuntime):
    """``BrowserRuntime`` stub: records spawned factories instead of running them."""

    def __init__(self, settings: Settings, session: SessionProvider) -> None:
        """Build an unstarted runtime and an empty factory list."""
        super().__init__(settings, session)
        self.factories: list[Callable[[], Coroutine[None, None, None]]] = []

    def spawn(self, factory: Callable[[], Coroutine[None, None, None]]) -> None:
        """Record the coroutine factory; the test runs it explicitly."""
        self.factories.append(factory)


class _AdminStack(NamedTuple):
    """Everything ``AdminService`` was built from, so tests can poke at each piece."""

    admin: AdminService
    runtime: _RecordingRuntime
    sessions: SessionRepository
    provider: SessionProvider
    auth: AuthGate
    source: _SyncSource


def _build_admin(case: ApiTestCase) -> _AdminStack:
    """Wire a real ``AdminService`` over stub browser pieces on ``case``'s DB."""
    settings = settings_for(case.tmp_path)
    deps = case.deps()
    workflow = build_workflow(settings, deps)
    registry = WorkflowRegistry()
    registry.register(workflow)
    sessions = SessionRepository(case.db)
    provider = SessionProvider(sessions, settings)
    jobs = JobRepository(case.db)
    auth = AuthGate(jobs, deps.events)
    runtime = _RecordingRuntime(settings, provider)
    runs = SyncRunRepository(case.db)
    closure = ClosureResolver(deps.items, jobs, deps.events)
    reconciler = Reconciler(
        workflow, deps.items, jobs, deps.attributes, deps.refs, runs, closure
    )
    source = _SyncSource()
    watcher = ListWatcher(workflow, source, reconciler, deps.events, auth, 30.0)
    worker = Worker(
        "w0", registry, deps.items, jobs, deps.events, auth, runtime, closure
    )
    dispatcher = Dispatcher(jobs, worker, auth, settings)
    admin = AdminService(
        settings,
        runtime,
        provider,
        sessions,
        runs,
        jobs,
        auth,
        dispatcher,
        {workflow.name: watcher},
        registry,
    )
    return _AdminStack(admin, runtime, sessions, provider, auth, source)


class AdminSyncTests(ApiTestCase):
    """Manual refresh refusal and the one spawned cycle (D-06, FR-2.13)."""

    def build_admin(self) -> _AdminStack:
        """Build the admin stack for this test's DB."""
        return _build_admin(self)

    def save_snapshot(self, stack: _AdminStack) -> None:
        """Store a cookie-less snapshot: enough to look logged in to the pre-check."""
        stack.sessions.save('{"cookies": []}', 0, "https://example")

    def test_unknown_workflow_is_404(self) -> None:
        stack = self.build_admin()
        with self.assertRaises(ApiError) as caught:
            stack.admin.request_sync("nope")
        self.assertEqual(caught.exception.status_code, 404)

    def test_refuses_without_a_snapshot(self) -> None:
        stack = self.build_admin()
        with self.assertRaises(ApiError) as caught:
            stack.admin.request_sync(WORKFLOW)
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(caught.exception.code, "login_required")
        self.assertEqual(stack.runtime.factories, [])

    def test_refuses_when_the_snapshot_is_expired(self) -> None:
        stack = self.build_admin()
        self.save_snapshot(stack)
        stack.provider.mark_expired()
        with self.assertRaises(ApiError) as caught:
            stack.admin.request_sync(WORKFLOW)
        self.assertEqual(caught.exception.code, "login_required")
        self.assertEqual(stack.runtime.factories, [])

    def test_refuses_while_paused(self) -> None:
        stack = self.build_admin()
        self.save_snapshot(stack)
        stack.auth.pause("test")
        with self.assertRaises(ApiError) as caught:
            stack.admin.request_sync(WORKFLOW)
        self.assertEqual(caught.exception.code, "login_required")
        self.assertEqual(stack.runtime.factories, [])

    def test_spawns_one_cycle_that_opens_the_page(self) -> None:
        stack = self.build_admin()
        self.save_snapshot(stack)
        stack.admin.request_sync(WORKFLOW)
        self.assertEqual(len(stack.runtime.factories), 1)
        asyncio.run(stack.runtime.factories[0]())
        self.assertEqual(stack.source.opens, 1)
        self.assertEqual(stack.source.calls, 1)


class UpdateInstallTests(ApiTestCase):
    """Install requests: 404 for unknown tags, 202 + waiting while jobs run."""

    release = updater.Release(
        tag="v0.5.5",
        published_at=datetime(2026, 10, 1, tzinfo=UTC),
        download_url="https://github.com/o/r/releases/download/v0.5.5/w.whl",
        sha256="aa",
    )

    def build_admin(self) -> _AdminStack:
        """Build the admin stack for this test's DB."""
        return _build_admin(self)

    def test_unknown_tag_is_404(self) -> None:
        """A tag GitHub does not have never starts an install."""
        stack = self.build_admin()
        with (
            mock.patch.object(config, "IS_SOURCE_CHECKOUT", False),
            mock.patch.object(updater, "release_by_tag", return_value=None),
            self.assertRaises(ApiError) as caught,
        ):
            stack.admin.install_update("v9.9.9")
        self.assertEqual(caught.exception.status_code, 404)
        self.assertEqual(caught.exception.code, "release_not_found")

    def test_source_checkout_is_409(self) -> None:
        """A dev checkout cannot self-install without the explicit override."""
        stack = self.build_admin()
        with (
            mock.patch.object(config, "IS_SOURCE_CHECKOUT", True),
            mock.patch.object(config, "UPDATE_ALLOW_SOURCE", False),
            self.assertRaises(ApiError) as caught,
        ):
            stack.admin.install_update("v0.5.5")
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(caught.exception.code, "update_blocked")

    def test_installs_immediately_when_idle(self) -> None:
        """An idle queue publishes installing and hands the tag to the install thread."""
        stack = self.build_admin()
        with (
            mock.patch.object(config, "IS_SOURCE_CHECKOUT", False),
            mock.patch.object(updater, "release_by_tag", return_value=self.release),
            mock.patch.object(updater, "apply_pending", return_value={}) as apply,
        ):
            result = stack.admin.install_update("v0.5.5")
            for _ in range(100):
                if apply.called:
                    break
                time.sleep(0.01)
            apply.assert_called_once_with(
                guard=stack.admin._update_block_reason,
                stop=stack.admin._stop_for_restart,
                tag="v0.5.5",
            )
        self.assertEqual(result.status, "installing")
        self.assertEqual(result.latest, "v0.5.5")

    def test_queues_behind_running_jobs(self) -> None:
        """A busy queue answers 202 with `waiting` and the reason, never an error."""
        stack = self.build_admin()
        with (
            mock.patch.object(config, "IS_SOURCE_CHECKOUT", False),
            mock.patch.object(updater, "release_by_tag", return_value=self.release),
            mock.patch.object(updater, "apply_pending", return_value={}),
            mock.patch.object(
                AdminService, "_update_block_reason", return_value="jobs are running"
            ),
        ):
            result = stack.admin.install_update("v0.5.5")
        self.assertEqual(result.status, "waiting")
        self.assertEqual(result.detail, "jobs are running")
        self.assertEqual(result.latest, "v0.5.5")

    def test_startup_check_is_spawned_once(self) -> None:
        """Startup schedules one non-blocking update check with force enabled."""
        stack = self.build_admin()
        stack.admin.start_update_check()
        self.assertEqual(len(stack.runtime.factories), 1)

        with mock.patch.object(
            updater, "check_for_update", return_value={}
        ) as check:
            asyncio.run(stack.runtime.factories[0]())

        check.assert_called_once_with(force=True)


if __name__ == "__main__":
    unittest.main()
