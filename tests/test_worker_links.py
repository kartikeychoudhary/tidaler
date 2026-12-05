"""Download-worker jobs without an ISRC, by TIDAL link, and per-job validation, all offline."""

import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

import pytest
from tidalapi.exceptions import ObjectNotFound
from typer.testing import CliRunner

from tidaler import cli
from tidaler import integration_worker as worker
from tidaler.helper.tidal import parse_tidal_url
from tidaler.helper.worker_http import WorkerError

CODE = "TCAFX2133359"


@pytest.fixture
def downloader(tmp_path: Path) -> Any:
    """Create an isolated download worker with fake credentials, a mocked session and mocked folder checks."""
    token = tmp_path / "token.json"
    token.write_text(json.dumps({"token_type": "Bearer", "access_token": "test-only", "refresh_token": "test-only"}))
    settings_file = tmp_path / "settings.json"
    settings_file.write_text("{}")
    settings = SimpleNamespace(data=SimpleNamespace(quality_audio="HI_RES_LOSSLESS"))
    session = Mock(expiry_time=datetime.now(UTC) + timedelta(hours=1), country_code="IN")
    session.load_oauth_session.return_value = True
    tidal = Mock(session=session, settings=settings)
    with (
        patch.object(worker, "path_config_base", return_value=str(tmp_path)),
        patch.object(worker, "path_file_token", return_value=str(token)),
        patch.object(worker, "path_file_settings", return_value=str(settings_file)),
        patch.object(worker, "Settings", return_value=settings),
        patch.object(worker, "Tidal", return_value=tidal),
        patch("tidaler.cli._prepare_resolved_download", return_value="LOSSLESS"),
    ):
        instance = worker.Worker("download", Mock(obj={}))
        try:
            yield instance, session
        finally:
            instance.close()


def final_events(event: Mock) -> dict[str, dict[str, Any]]:
    """Map each job ID to its last (done or error) event."""
    return {call.args[0]["id"]: call.args[0] for call in event.call_args_list if call.args[0]["status"] != "running"}


@pytest.mark.parametrize("isrc", [None, ""])
def test_download_without_isrc_reads_track_by_id(downloader: Any, tmp_path: Path, isrc: str | None) -> None:
    """A track ID without an ISRC downloads that track directly, in the same session, like the ISRC path."""
    instance, session = downloader
    found = Mock(id=7, available=True)
    session.track.return_value = found
    job: dict[str, Any] = {"id": "s", "track_id": 7, "folder": str(tmp_path)}
    if isrc is not None:
        job["isrc"] = isrc

    def download(*args: Any, **kwargs: Any) -> bool:
        kwargs["completed_files"].append(str(tmp_path / "song.flac"))
        return True

    with (
        patch.object(worker, "resolved_track") as resolved,
        patch("tidaler.cli._download", side_effect=download) as run,
    ):
        event = Mock()
        instance.handle({"action": "download", "jobs": [job]}, event)
        instance.handle({"action": "download", "jobs": [job]}, event)
    resolved.assert_not_called()
    session.track.assert_called_with("7")
    assert run.call_args.kwargs["resolved"] is found
    assert run.call_args.kwargs["try_login"] is False
    assert run.call_args.args[1] == ["https://tidal.com/browse/track/7"]
    assert final_events(event)["s"] == {
        "id": "s",
        "status": "done",
        "tidaler_event": True,
        "error": "",
        "files": [str(tmp_path / "song.flac")],
    }
    session.load_oauth_session.assert_called_once()


@pytest.mark.parametrize("missing", ["not_found", "unavailable"])
def test_unknown_track_id_fails_only_its_job(downloader: Any, tmp_path: Path, missing: str) -> None:
    """A track ID that doesn't exist or can't be played is that job's error, never a request failure."""
    instance, session = downloader
    gone: Any = ObjectNotFound() if missing == "not_found" else Mock(id=1, available=False)
    session.track.side_effect = [gone, Mock(id=2, available=True)]
    jobs = [
        {"id": "gone", "track_id": 1, "folder": str(tmp_path)},
        {"id": "next", "track_id": 2, "folder": str(tmp_path)},
    ]
    with patch("tidaler.cli._download", return_value=True) as run:
        event = Mock()
        instance.handle({"action": "download", "jobs": jobs}, event)
    final = final_events(event)
    assert final["gone"]["status"] == "error"
    assert final["gone"]["error"] == "TIDAL track not found or not available."
    assert final["next"]["status"] == "done"
    run.assert_called_once()


def test_url_job_downloads_link_in_session_without_login(downloader: Any, tmp_path: Path) -> None:
    """An album link downloads through the CLI's own URL handling, reports every file, and never logs in."""
    instance, session = downloader
    files = [str(tmp_path / "1.flac"), str(tmp_path / "2.flac")]

    def download(*args: Any, **kwargs: Any) -> bool:
        kwargs["completed_files"].extend(files)
        return True

    with (
        patch("tidaler.cli._download", side_effect=download) as run,
        patch("tidaler.cli.login") as login,
    ):
        event = Mock()
        album = {"id": "a", "url": "https://tidal.com/browse/album/42/u", "folder": str(tmp_path)}
        track = {"id": "t", "url": "https://listen.tidal.com/track/9", "folder": str(tmp_path)}
        instance.handle({"action": "download", "jobs": [album]}, event)
        instance.handle({"action": "download", "jobs": [track]}, event)
    login.assert_not_called()
    session.load_oauth_session.assert_called_once()
    session.track.assert_not_called()
    first, second = run.call_args_list
    assert first.args[1] == ["https://tidal.com/browse/album/42"]
    assert first.kwargs["try_login"] is False
    assert first.kwargs["resolved"] is None
    assert second.args[1] == ["https://listen.tidal.com/track/9"]
    final = final_events(event)
    assert final["a"]["status"] == "done"
    assert final["a"]["files"] == files
    stages = [call.args[0].get("stage") for call in event.call_args_list if call.args[0]["id"] == "a"]
    assert stages == ["validating", "downloading", None]


def test_url_job_that_cannot_be_resolved_is_an_error(downloader: Any, tmp_path: Path) -> None:
    """A link the downloader can't find reports an error for its job, not a silent success."""
    instance, _ = downloader

    def download(*args: Any, **kwargs: Any) -> bool:
        kwargs["failed_urls"].append(args[1][0])
        return True

    with patch("tidaler.cli._download", side_effect=download):
        event = Mock()
        job = {"id": "p", "url": "https://tidal.com/playlist/36ea71a8-445e", "folder": str(tmp_path)}
        instance.handle({"action": "download", "jobs": [job]}, event)
    assert final_events(event)["p"]["status"] == "error"
    assert final_events(event)["p"]["error"] == "TIDAL link not found or not available."


def test_one_invalid_job_never_sinks_the_batch(downloader: Any, tmp_path: Path) -> None:
    """Each malformed job gets its own error event while the valid ones still download."""
    instance, _ = downloader
    folder = str(tmp_path)
    jobs = [
        {"id": "bad-isrc", "track_id": 1, "isrc": "nope", "folder": folder},
        {"id": "bad-url", "url": "https://example.com/track/1", "folder": folder},
        {"id": "bad-kind", "url": "https://tidal.com/browse/user/1", "folder": folder},
        {"id": "bad-id", "track_id": "x", "folder": folder},
        {"id": "zero-id", "track_id": 0, "folder": folder},
        {"id": "none", "folder": folder},
        {"id": "both", "track_id": 1, "url": "https://tidal.com/browse/track/1", "folder": folder},
        {"id": "relative", "track_id": 1, "folder": "songs"},
        {"id": "flac", "track_id": 1, "folder": folder, "require_flac": "yes"},
        {"id": "good", "track_id": 1, "isrc": CODE, "folder": folder},
    ]
    with (
        patch.object(worker, "resolved_track", return_value=Mock(id=1)),
        patch("tidaler.cli._download", return_value=True) as run,
    ):
        event = Mock()
        instance.handle({"action": "download", "jobs": jobs}, event)
    final = final_events(event)
    assert {job_id: result["error"] for job_id, result in final.items() if result["status"] == "error"} == {
        "bad-isrc": "Invalid ISRC",
        "bad-url": "Invalid TIDAL URL",
        "bad-kind": "Invalid TIDAL URL",
        "bad-id": "Invalid track ID",
        "zero-id": "Invalid track ID",
        "none": "A track_id or url is required",
        "both": "Give either track_id or url, not both",
        "relative": "Download folder must be an absolute path",
        "flac": "require_flac must be boolean",
    }
    assert final["good"]["status"] == "done"
    run.assert_called_once()


def test_only_invalid_jobs_never_authenticate(downloader: Any, tmp_path: Path) -> None:
    """A request whose every job is invalid answers with job errors and makes no TIDAL request."""
    instance, session = downloader
    event = Mock()
    job = {"id": "x", "track_id": 1, "isrc": "bad", "folder": str(tmp_path)}
    assert instance.handle({"action": "download", "jobs": [job]}, event) == {}
    assert final_events(event)["x"]["error"] == "Invalid ISRC"
    session.load_oauth_session.assert_not_called()


@pytest.mark.parametrize(
    "request_body",
    [
        {"action": "isrc", "codes": [CODE]},
        {"action": "download"},
        {"action": "download", "jobs": []},
        {"action": "download", "jobs": [{"id": str(index), "track_id": 1} for index in range(21)]},
        {"action": "download", "jobs": [{"id": "a", "track_id": 1}, {"id": "a", "track_id": 2}]},
        {"action": "download", "jobs": [{"track_id": 1}]},
        {"action": "download", "jobs": [{"id": "a", "track_id": 1}], "delay": 601},
    ],
)
def test_request_level_problems_still_fail_the_request(downloader: Any, request_body: dict[str, Any]) -> None:
    """Unknown actions, bad job lists, job counts, IDs and delays keep failing the whole request."""
    instance, session = downloader
    output = io.StringIO()
    source = io.StringIO(json.dumps({"request_id": "r", **request_body}) + "\n")
    with patch.object(worker, "Worker", return_value=instance), patch("tidaler.cli._download") as run:
        worker.serve("download", Mock(obj={}), source, output)
    assert [json.loads(line) for line in output.getvalue().splitlines()] == [
        {
            "request_id": "r",
            "ok": False,
            "reason": "invalid_request",
            "error": "Check the worker request and Tidaler configuration.",
            "retry_after": 60,
        }
    ]
    run.assert_not_called()
    session.load_oauth_session.assert_not_called()


def test_rate_limit_while_reading_track_by_id_fails_the_request(downloader: Any, tmp_path: Path) -> None:
    """A TIDAL cooldown while reading a track by ID still fails the request with its retry_after."""
    instance, session = downloader
    session.track.side_effect = WorkerError("rate_limited", "Rate limited", 60)
    with pytest.raises(WorkerError) as failure:
        instance.handle({"action": "download", "jobs": [{"id": "s", "track_id": 1, "folder": str(tmp_path)}]}, Mock())
    assert failure.value.retry_after == 60


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://tidal.com/browse/track/123", ("track", "123", "https://tidal.com/browse/track/123")),
        ("https://tidal.com/browse/track/123/u", ("track", "123", "https://tidal.com/browse/track/123")),
        ("https://listen.tidal.com/album/9/track/77?u", ("track", "77", "https://listen.tidal.com/album/9/track/77")),
        ("https://tidal.com/browse/album/42", ("album", "42", "https://tidal.com/browse/album/42")),
        (
            "https://tidal.com/playlist/36ea71a8-445e",
            ("playlist", "36ea71a8-445e", "https://tidal.com/playlist/36ea71a8-445e"),
        ),
        ("https://tidal.com/browse/mix/0123abc", ("mix", "0123abc", "https://tidal.com/browse/mix/0123abc")),
        ("https://tidal.com/browse/video/5", ("video", "5", "https://tidal.com/browse/video/5")),
        ("https://evil.example/track/1", None),
        ("https://tidal.com.evil.example/track/1", None),
        ("ftp://tidal.com/track/1", None),
        ("https://tidal.com/browse/track/abc", None),
        ("https://tidal.com/browse/user/1", None),
        ("https://tidal.com", None),
        ("tidal", None),
    ],
)
def test_parse_tidal_url(url: str, expected: tuple[str, str, str] | None) -> None:
    """Only http(s) TIDAL links of a kind `tidaler dl` downloads are accepted."""
    assert parse_tidal_url(url) == expected


def test_process_url_reports_collection_files_and_missing_media(tmp_path: Path) -> None:
    """`tidaler dl`'s URL path forwards completed files from collections and records links it can't find."""
    settings = SimpleNamespace(
        data=SimpleNamespace(video_download=False, download_delay=False, quality_audio="LOSSLESS", quality_video="480")
    )
    ctx = Mock(obj={"tidal": Mock(settings=settings)})
    handling_app = Mock()
    handling_app.event_abort.is_set.return_value = False
    dl = Mock()
    completed: list[str] = []
    failed: list[str] = []
    with (
        patch.object(cli, "get_format_template", return_value="{track_title}"),
        patch.object(cli, "instantiate_media", side_effect=[Mock(), ObjectNotFound()]),
    ):
        album = "https://tidal.com/browse/album/42"
        missing = "https://tidal.com/browse/track/1"
        assert cli._process_url(dl, ctx, handling_app, album, 0, 1, completed, failed)
        dl.items.call_args.kwargs["on_completed"](tmp_path / "1.flac")
        assert cli._process_url(dl, ctx, handling_app, missing, 1, 1, completed, failed)
    assert completed == [str(tmp_path / "1.flac")]
    assert failed == [missing]


def test_config_json_reports_worker_link_capabilities(tmp_path: Path) -> None:
    """Clients can tell this worker accepts ISRC-less and link download jobs."""
    data = SimpleNamespace(
        download_base_path=str(tmp_path), quality_audio="LOSSLESS", extract_flac=True, download_dolby_atmos=False
    )
    with patch.object(cli, "Settings", return_value=SimpleNamespace(data=data)):
        result = CliRunner().invoke(cli.app, ["config-json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["protocol"] == 2
    assert payload["worker_protocol"] == 3
    assert payload["worker_features"] == [
        "download_without_isrc",
        "download_url",
        "download_job_errors",
        "account_playlists",
    ]
    assert "worker" in payload["commands"]
