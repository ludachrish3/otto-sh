"""Review mode in the library: load a saved export, serve it."""

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from otto.config.scope import MonitorSettings
from otto.models.monitor import MonitorExport
from otto.monitor.errors import MonitorInputError, MonitorTlsError, ReviewSourceError
from otto.monitor.event_ops import MAX_SAFE_EVENT_ID
from otto.monitor.review import (
    check_editable_document,
    export_review,
    load_review_document,
    parse_review_json,
    serve_review,
    view_only_ids,
)
from tests._fixtures.clock import LONG_DEADLINE, stepped_loop_clock
from tests._fixtures.fake_project import fake_project
from tests._fixtures.paths import CHECKOUT_ROOT

_REPEATED_IDS = CHECKOUT_ROOT / "web" / "fixtures" / "repeated-ids.json"


def _doc(*event_ids, session_ids=("s",)):
    events = [
        {"timestamp": "2026-07-01T08:00:00Z", **({} if i is None else {"id": i})} for i in event_ids
    ]
    return json.dumps(
        {
            "format": 1,
            "sessions": [
                {"id": sid, "start": "2026-07-01T08:00:00Z", "events": events}
                for sid in session_ids
            ],
        }
    ).encode()


def test_duplicate_session_ids_are_refused():
    with pytest.raises(ReviewSourceError, match="duplicate session id 'dup'"):
        parse_review_json(_doc(session_ids=("dup", "dup")), origin="x.json")


def test_event_id_beyond_browser_precision_is_refused():
    with pytest.raises(ReviewSourceError, match=rf"session 's'.*{2**53}"):
        parse_review_json(_doc(2**53), origin="x.json")
    loaded = parse_review_json(_doc(MAX_SAFE_EVENT_ID), origin="x.json")
    assert loaded.sessions[0].events[0].id == 2**53 - 1


@pytest.mark.parametrize("bad", [0, -4])
def test_non_positive_event_id_is_refused(bad):
    with pytest.raises(ReviewSourceError, match=rf"session 's'.*{bad}"):
        parse_review_json(_doc(1, bad), origin="x.json")


@pytest.mark.parametrize("bad", [True, 3.0, "3"], ids=["true", "float", "string"])
def test_non_integer_event_id_is_refused(bad):
    """A wire id is a JSON integer (#1035): ``true`` once loaded as id 1."""
    with pytest.raises(ReviewSourceError, match="valid integer"):
        parse_review_json(_doc(1, bad), origin="x.json")


def test_repeated_ids_fixture_loads_with_view_only_ids():
    document = load_review_document(path=_REPEATED_IDS)
    assert view_only_ids(document.sessions[0]) == frozenset({3})


def test_parse_review_json_names_its_origin():
    with pytest.raises(ReviewSourceError, match=r"upload\.json"):
        parse_review_json(b'{"format": 99}', origin="upload.json")
    with pytest.raises(ReviewSourceError, match=r"other\.json"):
        parse_review_json(_doc(0), origin="other.json")


def test_db_result_goes_through_the_same_validator(tmp_path):
    src = tmp_path / "x.db"
    src.write_bytes(b"")
    document = parse_review_json(_doc(1), origin="x")
    document.sessions[0].events[0].id = 0
    with (
        patch("otto.monitor.export.build_db_export", return_value=document),
        pytest.raises(ReviewSourceError, match="session 's'"),
    ):
        load_review_document(path=src)
    check_editable_document(parse_review_json(_doc(1), origin="x"), origin="x")


def test_unsupported_suffix_is_refused_naming_the_suffix(tmp_path):
    src = tmp_path / "x.csv"
    src.write_text("a,b")
    with pytest.raises(ReviewSourceError, match=r"suffix '\.csv'") as e:
        load_review_document(path=src)
    assert e.value.field == "source"


def test_invalid_json_export_is_refused(tmp_path):
    src = tmp_path / "x.json"
    src.write_text('{"format": 99}')
    with pytest.raises(ReviewSourceError, match="not a valid format:1 monitor export"):
        load_review_document(path=src)


def test_valid_json_export_loads(tmp_path):
    src = tmp_path / "x.json"
    src.write_text('{"format": 1, "sessions": []}')
    assert load_review_document(path=src).sessions == []


def test_unsupported_db_is_refused(tmp_path):
    src = tmp_path / "x.db"
    src.write_bytes(b"garbage")
    with pytest.raises(ReviewSourceError, match="not a monitor database"):
        load_review_document(path=src)


@pytest.mark.asyncio
async def test_serve_review_resolves_tls_from_the_given_projects_before_serving(tmp_path):
    src = tmp_path / "x.json"
    src.write_text('{"format": 1, "sessions": []}')
    bad = fake_project("r", monitor_settings=MonitorSettings(tls_cert=tmp_path / "missing.pem"))
    with (
        patch("otto.monitor.server.MonitorServer") as server_cls,
        pytest.raises(MonitorTlsError),
    ):
        await serve_review(path=src, projects=[bad])
    server_cls.assert_not_called()


@pytest.mark.asyncio
async def test_serve_review_serves_a_db_with_its_archive_path(tmp_path):
    src = tmp_path / "x.db"
    server = MagicMock(serve=AsyncMock())
    with (
        patch("otto.monitor.review.load_review_document", return_value=MagicMock()),
        patch("otto.monitor.server.MonitorServer", return_value=server) as server_cls,
    ):
        await serve_review(path=src, projects=[])
    kwargs = server_cls.call_args.kwargs
    assert (kwargs["mode"], kwargs["source_name"], kwargs["archive_path"]) == (
        "review",
        "x.db",
        src,
    )
    assert kwargs["tls_cert"] is None
    server.serve.assert_awaited_once()


@pytest.mark.asyncio
async def test_serve_review_serves_a_json_source_editable(tmp_path):
    from otto.monitor.server import MonitorServer

    src = tmp_path / "x.json"
    src.write_text('{"format": 1, "sessions": []}')
    served: list[MonitorServer] = []

    async def fake_serve(self):
        served.append(self)

    with patch.object(MonitorServer, "serve", fake_serve):
        await serve_review(path=src, projects=[])
    server = served[0]
    assert server.source_name == "x.json"
    assert server.unsaved_changes == 0
    current = server.source_slot.current
    assert current is not None
    assert current.kind == "json"


async def _stop_with_unsaved(tmp_path, unsaved, capsys, *, raises=None):
    from otto.monitor.server import MonitorServer

    src = tmp_path / "x.json"
    src.write_text('{"format": 1, "sessions": []}')

    async def fake_serve(self):
        current = self.source_slot.current
        assert current is not None
        current.revision += unsaved  # stand-in for `unsaved` acknowledged-less writes
        if raises is not None:
            raise raises

    with patch.object(MonitorServer, "serve", fake_serve):
        if raises is None:
            await serve_review(path=src, projects=[])
        else:
            with pytest.raises(type(raises)):
                await serve_review(path=src, projects=[])
    return capsys.readouterr().out


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("unsaved", "text"),
    [
        (1, "Warning: 1 unsaved change to x.json since the last export is lost."),
        (3, "Warning: 3 unsaved changes to x.json since the last export are lost."),
    ],
)
async def test_stop_with_unsaved_edits_warns_with_the_count(tmp_path, capsys, unsaved, text):
    out = " ".join((await _stop_with_unsaved(tmp_path, unsaved, capsys)).split())
    assert text in out


@pytest.mark.asyncio
@pytest.mark.parametrize("exc", [RuntimeError("serve died"), asyncio.CancelledError()])
async def test_an_interrupted_serve_still_warns_and_propagates(tmp_path, capsys, exc):
    out = " ".join((await _stop_with_unsaved(tmp_path, 2, capsys, raises=exc)).split())
    assert "Warning: 2 unsaved changes to x.json" in out


@pytest.mark.asyncio
async def test_serve_review_of_a_db_reports_no_unsaved_changes(tmp_path):
    from otto.monitor.server import MonitorServer

    src = tmp_path / "x.db"
    src.write_bytes(b"")
    served: list[MonitorServer] = []

    async def fake_serve(self):
        served.append(self)

    document = parse_review_json(_doc(1), origin="x")
    with (
        patch("otto.monitor.review.load_review_document", return_value=document),
        patch.object(MonitorServer, "serve", fake_serve),
    ):
        await serve_review(path=src, projects=[])
    current = served[0].source_slot.current
    assert current is not None
    assert current.kind == "db"
    assert served[0].unsaved_changes == 0


@pytest.mark.asyncio
async def test_stop_with_nothing_unsaved_is_silent(tmp_path, capsys):
    assert "unsaved" not in await _stop_with_unsaved(tmp_path, 0, capsys)


@pytest.mark.asyncio
async def test_serve_review_hands_the_server_the_declared_cert_and_key(tmp_path, tls_pair):
    cert, key = tls_pair
    src = tmp_path / "x.json"
    src.write_text('{"format": 1, "sessions": []}')
    project = fake_project("r", monitor_settings=MonitorSettings(tls_cert=cert, tls_key=key))
    server = MagicMock(serve=AsyncMock())
    with patch("otto.monitor.server.MonitorServer", return_value=server) as server_cls:
        await serve_review(path=src, projects=[project])
    kwargs = server_cls.call_args.kwargs
    assert (kwargs["tls_cert"], kwargs["tls_key"]) == (cert, key)


# ── Convert, headless, bounded ───────────────────────────────────────────────


def _db_source(tmp_path):
    from _archive import _make_archive

    path, session_id = _make_archive(tmp_path)
    return Path(path), session_id


def test_export_review_db_to_json(tmp_path):
    src, session_id = _db_source(tmp_path)
    out = tmp_path / "sub" / "out.json"
    document = export_review(path=src, export=out)
    written = MonitorExport.model_validate_json(out.read_text())
    assert [s.id for s in written.sessions] == [session_id]
    assert written == document


def test_a_conversion_names_what_it_wrote_in_the_live_runs_words(tmp_path, caplog):
    """One INFO line, from the same builder as a live run's end line."""
    import logging

    src, _session_id = _db_source(tmp_path)
    out = tmp_path / "out.json"
    with caplog.at_level(logging.INFO, logger="otto.monitor"):
        export_review(path=src, export=out)
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Monitor: ")]
    assert lines == [f"Monitor: wrote {out} (1 session)"]


def test_export_review_json_onto_itself_normalises(tmp_path):
    src = tmp_path / "x.json"
    src.write_text(
        json.dumps(
            {
                "format": 1,
                "future_field": 1,
                "sessions": [
                    {"id": "s", "start": "2026-07-01T08:00:00Z", "label": None, "extra": 2}
                ],
            }
        )
    )
    export_review(path=src, export=src)
    raw = json.loads(src.read_text())
    assert "future_field" not in raw
    assert "label" not in raw["sessions"][0]
    assert "extra" not in raw["sessions"][0]
    assert MonitorExport.model_validate_json(src.read_text()).sessions[0].id == "s"


def test_db_source_exported_onto_itself_refused(tmp_path):
    src, _ = _db_source(tmp_path)
    before = src.read_bytes()
    with pytest.raises(MonitorInputError) as e:
        export_review(path=src, export=src)
    assert e.value.field == "export"
    assert src.read_bytes() == before


def test_db_source_alias_refused_through_export_review_directly(tmp_path):
    src, _ = _db_source(tmp_path)
    link = tmp_path / "alias.json"
    link.symlink_to(src)
    with pytest.raises(MonitorInputError, match="same file") as e:
        export_review(path=src, export=link)
    assert e.value.field == "export"
    assert src.read_bytes()[:6] == b"SQLite"


@pytest.mark.asyncio
async def test_headless_review_without_export_only_loads(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text('{"format": 99}')
    good = tmp_path / "good.json"
    good.write_text('{"format": 1, "sessions": []}')
    with patch("otto.monitor.server.MonitorServer") as server_cls:
        with pytest.raises(ReviewSourceError):
            await serve_review(path=bad, projects=[], dashboard=False)
        assert await serve_review(path=good, projects=[], dashboard=False) is None
    server_cls.assert_not_called()


@pytest.mark.asyncio
async def test_headless_review_skips_tls(tmp_path):
    src = tmp_path / "x.json"
    src.write_text('{"format": 1, "sessions": []}')
    bad = fake_project("r", monitor_settings=MonitorSettings(tls_cert=tmp_path / "missing.pem"))
    out = tmp_path / "out.json"
    with patch("otto.monitor.server.MonitorServer") as server_cls:
        await serve_review(path=src, projects=[bad], dashboard=False, export=out)
    server_cls.assert_not_called()
    assert MonitorExport.model_validate_json(out.read_text()).sessions == []


@pytest.mark.asyncio
async def test_review_invalid_duration_refused_in_headless_too(tmp_path):
    src = tmp_path / "x.json"
    src.write_text('{"format": 1, "sessions": []}')
    out = tmp_path / "out.json"
    for dashboard in (True, False):
        with pytest.raises(MonitorInputError) as e:
            await serve_review(path=src, projects=[], duration=0, dashboard=dashboard, export=out)
        assert e.value.field == "duration"
    assert not out.exists()


def _serve_forever(serving: asyncio.Event):
    async def serve(self):
        serving.set()
        await asyncio.Event().wait()

    return serve


@pytest.mark.asyncio
async def test_review_duration_bounds_serving(tmp_path):
    from otto.monitor.server import MonitorServer

    src = tmp_path / "x.json"
    src.write_text('{"format": 1, "sessions": []}')
    serving = asyncio.Event()
    with (
        patch.object(MonitorServer, "serve", _serve_forever(serving)),
        stepped_loop_clock() as clock,
    ):
        task = asyncio.ensure_future(serve_review(path=src, projects=[], duration=LONG_DEADLINE))
        await serving.wait()
        assert not task.done()
        clock.advance()
        assert await task is None


@pytest.mark.asyncio
async def test_unsaved_warning_still_fires_on_timed_stop(tmp_path, capsys):
    from otto.monitor.server import MonitorServer

    src = tmp_path / "x.json"
    src.write_text('{"format": 1, "sessions": []}')

    async def edit_then_wait(self):
        current = self.source_slot.current
        assert current is not None
        current.revision += 2
        serving.set()
        await asyncio.Event().wait()

    serving = asyncio.Event()
    with (
        patch.object(MonitorServer, "serve", edit_then_wait),
        stepped_loop_clock() as clock,
    ):
        task = asyncio.ensure_future(serve_review(path=src, projects=[], duration=LONG_DEADLINE))
        await serving.wait()
        clock.advance()
        await task
    assert "Warning: 2 unsaved changes to x.json" in " ".join(capsys.readouterr().out.split())


@pytest.mark.asyncio
async def test_cancelling_the_outer_task_warns_and_propagates(tmp_path, capsys):
    from otto.monitor.server import MonitorServer

    src = tmp_path / "x.json"
    src.write_text('{"format": 1, "sessions": []}')
    serving = asyncio.Event()

    async def edit_then_wait(self):
        current = self.source_slot.current
        assert current is not None
        current.revision += 2
        serving.set()
        await asyncio.Event().wait()

    with patch.object(MonitorServer, "serve", edit_then_wait):
        task = asyncio.ensure_future(serve_review(path=src, projects=[]))
        await serving.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert "Warning: 2 unsaved changes to x.json" in " ".join(capsys.readouterr().out.split())
