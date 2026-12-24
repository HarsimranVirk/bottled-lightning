"""Updater unit tests — no network, no real installs."""

import email.message
import json
import sqlite3
import ssl
import tempfile
import unittest
import urllib.error
import zipfile
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from app import config, updater
from app.utils.json import JsonValue


def _wheel(name: str, version: str) -> Path:
    """Build a fake wheel file containing only a version."""
    path = Path(tempfile.mkdtemp()) / name
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("app/__init__.py", f'__version__ = "{version}"\n')
    return path


class VersionTests(unittest.TestCase):
    """Version comparison rules."""
    def test_newer(self) -> None:
        """Newer versions compare greater, including differing segment counts."""
        self.assertTrue(updater.is_newer("v0.3.1", "0.3.0"))
        self.assertTrue(updater.is_newer("0.4", "0.3.9"))
        self.assertTrue(updater.is_newer("1.0.0", "0.99.99"))

    def test_not_newer(self) -> None:
        """Equal and older versions are not newer."""
        self.assertFalse(updater.is_newer("v0.3.0", "0.3.0"))
        self.assertFalse(updater.is_newer("0.3.0rc1", "0.3.0"))
        self.assertFalse(updater.is_newer("0.2.9", "0.3.0"))

    def test_garbage_version_does_not_raise(self) -> None:
        """Malformed versions are handled without exceptions."""
        self.assertFalse(updater.is_newer("nightly", "0.3.0"))


class AssetTests(unittest.TestCase):
    """Wheel selection from release assets."""
    def test_prefers_project_wheel_and_newest_version(self) -> None:
        """The project wheel wins; otherwise the newest applies."""
        assets: list[dict[str, str]] = [
            {"name": "bottled_lightning-0.2.0-py3-none-any.whl"},
            {"name": "bottled_lightning-0.10.0-py3-none-any.whl"},
            {"name": "unrelated-9.9.9-py3-none-any.whl"},
            {"name": "notes.txt"},
        ]
        picked = updater.select_wheel_asset(assets)
        assert picked is not None
        self.assertEqual(picked["name"], "bottled_lightning-0.10.0-py3-none-any.whl")

    def test_falls_back_to_any_wheel(self) -> None:
        """Any wheel is accepted when none match the project name."""
        picked = updater.select_wheel_asset([{"name": "thing-1.0-py3-none-any.whl"}])
        assert picked is not None
        self.assertEqual(picked["name"], "thing-1.0-py3-none-any.whl")

    def test_no_wheel(self) -> None:
        """No wheel yields None rather than a guess."""
        self.assertIsNone(updater.select_wheel_asset([{"name": "notes.txt"}]))


class CheckTests(unittest.TestCase):
    """Update checks against a mocked GitHub API."""
    def setUp(self) -> None:
        """Isolate updater state between tests."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state_file = Path(tmp.name) / "update_state.json"
        for patch in (
            mock.patch.object(config, "UPDATE_STATE_FILE", self.state_file),
            mock.patch.object(updater, "current_version", return_value="0.3.0"),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    @staticmethod
    def _payload(tag: str, wheels: Iterable[str] = ("0.3.0",)) -> dict[str, JsonValue]:
        """Build a release payload for the mocked API."""
        return {
            "tag_name": tag,
            "published_at": "2026-01-01T00:00:00Z",
            "body": "release notes",
            "assets": [
                {
                    "name": f"bottled_lightning-{version}-py3-none-any.whl",
                    "browser_download_url": f"https://github.com/o/r/releases/download/{tag}/"
                    f"bottled_lightning-{version}-py3-none-any.whl",
                    "digest": "sha256:deadbeef",
                }
                for version in wheels
            ],
        }

    def test_update_available(self) -> None:
        """A newer release reports update-available with its URL and digest."""
        with mock.patch.object(
            updater, "_fetch_json", return_value=self._payload("v0.4.0", ["0.4.0"])
        ):
            result = updater.check_for_update(force=True)
        self.assertTrue(result["update_available"])
        self.assertEqual(result["latest"], "v0.4.0")
        self.assertIn("bottled_lightning-0.4.0", str(result.get("download_url")))
        self.assertEqual(result["status"], "update-available")
        self.assertEqual(result["sha256"], "deadbeef")
        self.assertTrue(self.state_file.exists())

    def test_up_to_date(self) -> None:
        """An equal version reports up-to-date."""
        with mock.patch.object(updater, "_fetch_json", return_value=self._payload("v0.3.0")):
            result = updater.check_for_update(force=True)
        self.assertFalse(result["update_available"])
        self.assertEqual(result["status"], "up-to-date")

    def test_missing_repo_is_not_an_error(self) -> None:
        """A 404 is a normal up-to-date result."""
        error = urllib.error.HTTPError(
            "https://api.github.com/x", 404, "Not Found", email.message.Message(), None
        )
        self.addCleanup(error.close)
        with mock.patch.object(updater, "_fetch_json", side_effect=error):
            result = updater.check_for_update(force=True)
        self.assertEqual(result["status"], "up-to-date")
        self.assertFalse(result["update_available"])
        self.assertIsNone(result["error"])
        self.assertIn("no releases", str(result.get("detail")))

    def test_network_failure_is_reported_not_raised(self) -> None:
        """Network errors become a failed status, never an exception."""
        with mock.patch.object(updater, "_fetch_json", side_effect=OSError("offline")):
            result = updater.check_for_update(force=True)
        self.assertEqual(result["status"], "failed")
        self.assertIn("offline", str(result.get("error")))
        self.assertFalse(result["update_available"])

    def test_release_without_wheel_fails_loudly(self) -> None:
        """A release with no wheel is reported as failed."""
        payload = self._payload("v0.4.0")
        payload["assets"] = []
        with mock.patch.object(updater, "_fetch_json", return_value=payload):
            result = updater.check_for_update(force=True)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"], "missing wheel asset")

    def test_cache_avoids_repeated_github_calls(self) -> None:
        """A fresh cache short-circuits the network."""
        fetch = mock.Mock(return_value=self._payload("v0.4.0", ["0.4.0"]))
        with mock.patch.object(updater, "_fetch_json", fetch):
            updater.check_for_update(force=True)
            second = updater.check_for_update(force=False)
        self.assertEqual(fetch.call_count, 1)
        self.assertTrue(second["update_available"])

    def test_stale_cache_is_refetched(self) -> None:
        """A cache older than the TTL no longer short-circuits the network."""
        with mock.patch.object(
            updater, "_fetch_json", return_value=self._payload("v0.4.0", ["0.4.0"])
        ):
            updater.check_for_update(force=True)
        cached = json.loads(self.state_file.read_text())
        cached["checked_at"] = "2020-01-01T00:00:00+00:00"
        self.state_file.write_text(json.dumps(cached))

        fetch = mock.Mock(return_value=self._payload("v0.5.0", ["0.5.0"]))
        with mock.patch.object(updater, "_fetch_json", fetch):
            result = updater.check_for_update(force=False)

        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(result["latest"], "v0.5.0")

    def test_failure_is_not_cached(self) -> None:
        """A failed check is published but never written to the cache.

        Otherwise the auto loop (force=False) would replay the failure for the whole TTL
        instead of retrying the network, which is how one bad boot handshake became a
        six-hour error on screen.
        """
        fetch = mock.Mock(side_effect=OSError("offline"))
        with mock.patch.object(updater, "_fetch_json", fetch):
            first = updater.check_for_update(force=False)
        self.assertEqual(first["status"], "failed")
        self.assertFalse(self.state_file.exists())

        with mock.patch.object(
            updater, "_fetch_json", return_value=self._payload("v0.4.0", ["0.4.0"])
        ) as retry:
            second = updater.check_for_update(force=False)

        self.assertEqual(second["status"], "update-available")
        self.assertEqual(retry.call_count, 1)
        self.assertTrue(self.state_file.exists())

    def test_legacy_cached_failure_is_ignored(self) -> None:
        """A failed row written by an older version does not short-circuit the check."""
        now = datetime.now(UTC).isoformat()
        self.state_file.write_text(
            json.dumps({"status": "failed", "error": "old", "detail": "old", "checked_at": now})
        )

        fetch = mock.Mock(return_value=self._payload("v0.4.0", ["0.4.0"]))
        with mock.patch.object(updater, "_fetch_json", fetch):
            result = updater.check_for_update(force=False)

        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(result["status"], "update-available")

    def test_certificate_failure_is_readable(self) -> None:
        """A certificate error becomes a sentence; the raw text stays in detail."""
        cause = ssl.SSLCertVerificationError(
            "certificate verify failed: unable to get local issuer certificate"
        )
        error = urllib.error.URLError(cause)
        with mock.patch.object(updater, "_fetch_json", side_effect=error):
            result = updater.check_for_update(force=True)

        self.assertEqual(result["status"], "failed")
        self.assertIn("certificate", str(result["error"]))
        self.assertIn("unable to get local issuer", str(result["detail"]))
        self.assertIsNone(result["latest"])
        self.assertIsNone(result["download_url"])

    def test_http_failure_names_the_status(self) -> None:
        """A non-404 HTTP error reports the status code, not a bare exception repr."""
        error = urllib.error.HTTPError(
            "https://api.github.com/x", 503, "Service Unavailable", email.message.Message(), None
        )
        self.addCleanup(error.close)
        with mock.patch.object(updater, "_fetch_json", side_effect=error):
            result = updater.check_for_update(force=True)

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"], "GitHub returned HTTP 503")
        self.assertIn("503", str(result["detail"]))


class WheelTests(unittest.TestCase):
    """Wheel verification guards."""
    def test_verify_matching_version(self) -> None:
        """A wheel with the expected version verifies."""
        path = _wheel("bottled_lightning-1.2.3-py3-none-any.whl", "1.2.3")
        updater.verify_wheel(path, expected_version="v1.2.3")

    def test_verify_mismatched_version(self) -> None:
        """A version mismatch is rejected."""
        path = _wheel("bottled_lightning-1.2.3-py3-none-any.whl", "1.2.3")
        with self.assertRaises(updater.UpdateError):
            updater.verify_wheel(path, expected_version="1.2.4")

    def test_reject_non_wheel(self) -> None:
        """Non-wheel files are rejected."""
        path = Path(tempfile.mkdtemp()) / "fake.whl"
        path.write_bytes(b"not a zip")
        with self.assertRaises(updater.UpdateError):
            updater.verify_wheel(path)

    def test_sha256(self) -> None:
        """Digest verification accepts and rejects correctly."""
        path = Path(tempfile.mkdtemp()) / "blob"
        path.write_bytes(b"abc")
        self.assertEqual(
            updater.sha256_file(path),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
        )

    def test_download_url_must_be_github(self) -> None:
        """Only GitHub-hosted downloads are accepted."""
        with self.assertRaises(updater.UpdateError):
            updater._validate_url("https://evil.example.com/x.whl")
        with self.assertRaises(updater.UpdateError):
            updater._validate_url("http://github.com/x.whl")
        self.assertEqual(
            updater._validate_url("https://github.com/x.whl"), "https://github.com/x.whl"
        )


class ReleaseTests(unittest.TestCase):
    """Release listing and lookup."""

    @staticmethod
    def _payload(tag: str, **overrides: JsonValue) -> dict[str, JsonValue]:
        """A GitHub release object with one wheel asset."""
        base: dict[str, JsonValue] = {
            "tag_name": tag,
            "published_at": "2026-11-14T00:00:00Z",
            "draft": False,
            "assets": [
                {
                    "name": f"bottled_lightning-{tag.removeprefix('v')}-py3-none-any.whl",
                    "browser_download_url": f"https://github.com/o/r/releases/download/{tag}/w.whl",
                    "digest": "sha256:deadbeef",
                }
            ],
        }
        base.update(overrides)
        return base

    def test_release_by_tag_found(self) -> None:
        """A published release resolves to its tag, URL and digest."""
        with mock.patch.object(updater, "_fetch_json", return_value=self._payload("v0.5.6")):
            release = updater.release_by_tag("v0.5.6")
        assert release is not None
        self.assertEqual(release.tag, "v0.5.6")
        self.assertEqual(release.sha256, "deadbeef")

    def test_release_by_tag_missing_is_none(self) -> None:
        """A 404 means the tag does not exist, not an error."""
        error = urllib.error.HTTPError(
            "https://api.github.com/x", 404, "Not Found", email.message.Message(), None
        )
        self.addCleanup(error.close)
        with mock.patch.object(updater, "_fetch_json", side_effect=error):
            self.assertIsNone(updater.release_by_tag("v9.9.9"))

    def test_release_by_tag_without_wheel_raises(self) -> None:
        """A release with no wheel cannot be installed."""
        payload = self._payload("v0.5.6", assets=[])
        with mock.patch.object(updater, "_fetch_json", return_value=payload):
            with self.assertRaises(updater.UpdateError):
                updater.release_by_tag("v0.5.6")

    def test_list_releases_asks_for_five_and_skips_drafts(self) -> None:
        """The picker only ever sees the latest five usable releases."""
        fetch = mock.Mock(
            return_value=[
                self._payload("v0.5.6"),
                self._payload("v0.5.5", draft=True),
                self._payload("v0.5.4", assets=[]),
            ]
        )
        with mock.patch.object(updater, "_fetch_json_value", fetch):
            releases = updater.list_releases()
        self.assertIn("per_page=5", fetch.call_args.args[0])
        self.assertEqual([release.tag for release in releases], ["v0.5.6"])

    def test_wheel_schema_version(self) -> None:
        """The schema version is read from the wheel; a wheel without it yields None."""
        with_schema = _wheel("bottled_lightning-0.5.6-py3-none-any.whl", "0.5.6")
        with zipfile.ZipFile(with_schema, "a") as archive:
            archive.writestr("app/db/schema.py", "SCHEMA_VERSION = 6\n")
        self.assertEqual(updater._wheel_schema_version(with_schema), 6)
        self.assertIsNone(updater._wheel_schema_version(_wheel("bare.whl", "0.5.6")))


class SnapshotTests(unittest.TestCase):
    """The automatic pre-rollback database snapshot."""

    def test_older_wheel_schema_snapshots_a_newer_database(self) -> None:
        """Rolling a schema-6 database back to a schema-4 wheel leaves a restore point."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = Path(tmp.name) / "app.db"
        conn = sqlite3.connect(db)
        conn.execute("PRAGMA user_version = 6")
        conn.commit()
        conn.close()
        wheel = _wheel("bottled_lightning-0.3.0-py3-none-any.whl", "0.3.0")
        with zipfile.ZipFile(wheel, "a") as archive:
            archive.writestr("app/db/schema.py", "SCHEMA_VERSION = 4\n")
        with mock.patch.object(config, "DB_PATH", db):
            updater._snapshot_before_downgrade(wheel, "v0.3.0")
        written = list((Path(tmp.name) / "db-backups").glob("app-*-to-v0.3.0-*.db"))
        self.assertEqual(len(written), 1)


class ApplyTests(unittest.TestCase):
    """The install pipeline, with network, pip and exec all mocked."""

    def setUp(self) -> None:
        """Isolate state, install dir and the release payload."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.install_dir = Path(tmp.name) / "updates"
        state: dict[str, JsonValue] = {"status": "idle", "detail": "", "result": None}
        for patch in (
            mock.patch.object(config, "UPDATE_INSTALL_DIR", self.install_dir),
            mock.patch.object(updater, "_state", state),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    @staticmethod
    def _release(**overrides: JsonValue) -> dict[str, JsonValue]:
        """A pending release result."""
        base: dict[str, JsonValue] = {
            "status": "update-available",
            "update_available": True,
            "latest": "v0.4.0",
            "download_url": "https://github.com/o/r/releases/download/v0.4.0/x.whl",
            "sha256": "aa",
            "error": None,
        }
        base.update(overrides)
        return base

    def test_waits_for_the_queue_then_installs(self) -> None:
        """A click during a running queue waits, then installs once the guard clears."""
        reasons = iter(["jobs are running", None])
        with (
            mock.patch.object(updater, "check_for_update", return_value=self._release()),
            mock.patch.object(updater, "_download"),
            mock.patch.object(updater, "sha256_file", return_value="aa"),
            mock.patch.object(updater, "verify_wheel"),
            mock.patch.object(updater, "_install"),
            mock.patch.object(updater, "_restart"),
            mock.patch("app.updater.time.sleep") as sleep,
        ):
            result = updater.apply_pending(guard=lambda: next(reasons))
        self.assertEqual(result["status"], "installed")
        sleep.assert_called_once_with(updater._WAIT_POLL_SECONDS)

    def test_installs_an_older_release_by_tag(self) -> None:
        """A rollback installs the chosen tag even though it is older than the build."""
        release = updater.Release(
            tag="v0.3.0",
            published_at=datetime(2026, 1, 1, tzinfo=UTC),
            download_url="https://github.com/o/r/releases/download/v0.3.0/x.whl",
            sha256="aa",
        )
        with (
            mock.patch.object(updater, "release_by_tag", return_value=release) as by_tag,
            mock.patch.object(updater, "_download"),
            mock.patch.object(updater, "sha256_file", return_value="aa"),
            mock.patch.object(updater, "verify_wheel") as verify,
            mock.patch.object(updater, "_snapshot_before_downgrade"),
            mock.patch.object(updater, "_install"),
            mock.patch.object(updater, "_restart") as restart,
        ):
            result = updater.apply_pending(tag="v0.3.0")
        self.assertEqual(result["status"], "installed")
        by_tag.assert_called_once_with("v0.3.0")
        self.assertEqual(verify.call_args.kwargs["expected_version"], "v0.3.0")
        restart.assert_called_once()

    def test_unknown_tag_fails_without_installing(self) -> None:
        """A tag GitHub does not have publishes a failure and installs nothing."""
        with (
            mock.patch.object(updater, "release_by_tag", return_value=None),
            mock.patch.object(updater, "_install") as install,
        ):
            result = updater.apply_pending(tag="v9.9.9")
        self.assertEqual(result["status"], "failed")
        self.assertIn("v9.9.9", str(result["error"]))
        install.assert_not_called()

    def test_digest_mismatch_is_reported(self) -> None:
        """A wheel whose digest differs is never installed."""
        with (
            mock.patch.object(
                updater, "check_for_update", return_value=self._release()
            ),
            mock.patch.object(updater, "_download"),
            mock.patch.object(updater, "sha256_file", return_value="bb"),
            mock.patch.object(updater, "_install") as install,
        ):
            result = updater.apply_pending()
        self.assertEqual(result["status"], "failed")
        self.assertIn("digest mismatch", str(result["error"]))
        install.assert_not_called()

    def test_install_failure_is_reported(self) -> None:
        """A pip failure leaves the app on the current version."""
        with (
            mock.patch.object(
                updater, "check_for_update", return_value=self._release()
            ),
            mock.patch.object(updater, "_download"),
            mock.patch.object(updater, "sha256_file", return_value="aa"),
            mock.patch.object(updater, "verify_wheel"),
            mock.patch.object(
                updater,
                "_install",
                side_effect=updater.UpdateError("pip install failed: boom"),
            ),
        ):
            result = updater.apply_pending()
        self.assertEqual(result["status"], "failed")
        self.assertIn("boom", str(result["error"]))

    def test_success_stops_then_restarts(self) -> None:
        """A verified wheel installs, then the process is restarted."""
        stop = mock.Mock()
        with (
            mock.patch.object(
                updater, "check_for_update", return_value=self._release()
            ),
            mock.patch.object(updater, "_download"),
            mock.patch.object(updater, "sha256_file", return_value="aa"),
            mock.patch.object(updater, "verify_wheel"),
            mock.patch.object(updater, "_install"),
            mock.patch.object(updater, "_restart") as restart,
        ):
            result = updater.apply_pending(stop=stop)
        self.assertEqual(result["status"], "installed")
        stop.assert_called_once()
        restart.assert_called_once()


if __name__ == "__main__":
    unittest.main()
