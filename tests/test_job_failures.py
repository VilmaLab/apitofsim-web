import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from importlib.resources import files
from pathlib import Path
from urllib.parse import urlparse

import duckdb
import numpy as np
import pyarrow as pa
import pytest
from apitofsim.api import Counters
from apitofsim.recording import EVENT_SCHEMA
from apitofsim.workflow import DatabasePaths
from playwright.sync_api import expect
from starlette.requests import Request

from vms import settings
from vms.app import analysis, app
from vms.db import open_result_db
from vms.jobs import run as job_runner
from vms.jobs.failures import IncompleteOutputError, failure_path, validate_output
from vms.jobs.queue import consume_event, fail_job, finish_job, get_status_dict
from vms.jobs.run import simulation_events, update_analysis
from vms.resources import templates

JOB_ID = "a" * 32
VMS_DIR = Path(__file__).resolve().parents[1] / "src/vms"


@pytest.fixture
def job(monkeypatch, tmp_path):
    result_path = tmp_path / f"{JOB_ID}.apitofsim"
    monkeypatch.setattr(settings, "results_dir", tmp_path)
    # The app and the job queue share one status table.
    status = get_status_dict()
    status.clear()
    info = {"status": "running", "result_db_path": str(result_path), "last_update": {}}
    status[JOB_ID] = info
    yield result_path, info
    status.clear()


def request(path="/analysis/updates"):
    return Request(
        {
            "type": "http",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "root_path": "",
            "query_string": f"jobid={JOB_ID}".encode(),
            "headers": [(b"accept", b"text/event-stream")],
            "server": ("testserver", 80),
            "app": app,
            "router": app.router,
            "session": {},
        }
    )


def run_async(function, *args):
    # Playwright's session-scoped sync API may already own this thread's loop.
    with ThreadPoolExecutor() as executor:
        return executor.submit(lambda: asyncio.run(function(*args))).result()


def read_stream():
    async def read():
        info = get_status_dict().get(JOB_ID)
        if info is not None and "aiter" in info:
            # The scheduler now owns output handling; SSE only replays its state.
            references = info.pop("aiter")
            try:
                async for reference in references:
                    event, data = await reference
                    consume_event(info, event, data)
            except Exception as exc:
                fail_job(info, exc)
            finish_job(info)
        response = await update_analysis(request())
        return b"".join([chunk async for chunk in response.body_iterator]).decode()

    return run_async(read)


class References:
    """Ray's generator yields awaitable object references, including failed ones."""

    def __init__(self, events):
        self.events = iter(events)

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            event = next(self.events)
        except StopIteration:
            raise StopAsyncIteration from None

        async def resolve():
            if isinstance(event, Exception):
                raise event
            return event

        return resolve()


@pytest.mark.parametrize("unrelated_failure", [False, True])
def test_worker_failure_saved_in_database_and_sidecar(
    monkeypatch, job, test_db, unrelated_failure
):
    result_path, _ = job

    def broken_run(context, **arguments):
        db = open_result_db(test_db, result_path, readonly=False)
        context["db"] = db
        context["run_id"] = db.insert_run(db.insert_config("test", {}))
        context["stage"] = "skimmer"
        if unrelated_failure:
            failure_id = db.record_failure(
                context["run_id"], "RuntimeError", "Earlier attempt"
            )
            execution = db.begin_execution(context["run_id"], 1, None, [])
            db.finish_execution(execution, "failed", failure_id=failure_id)
        yield b"stage", "skimmer"
        raise ValueError("Injected preliminary failure")

    monkeypatch.setattr(job_runner, "_run_simulation", broken_run)
    events = list(simulation_events(result_db_path=str(result_path)))
    assert events[-1][0] == b"failure"
    failure = json.loads(events[-1][1])
    assert failure["stage"] == "skimmer"
    assert "ValueError: Injected preliminary failure" in failure["traceback"]
    assert json.loads(failure_path(result_path).read_text()) == failure
    with duckdb.connect(
        DatabasePaths(result_path).duckdb, read_only=True
    ) as connection:
        name, message, diagnostics = connection.execute(
            "SELECT exc_name, msg, diagnostics FROM experiment_failure ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert connection.execute(
            "SELECT count(*) FROM experiment_failure"
        ).fetchone() == (2 if unrelated_failure else 1,)
        if unrelated_failure:
            assert connection.execute(
                "SELECT count(*) FROM event_execution JOIN experiment_failure "
                "ON event_execution.failure_id = experiment_failure.id"
            ).fetchone() == (1,)
            assert connection.execute(
                "SELECT msg, diagnostics FROM experiment_failure ORDER BY id LIMIT 1"
            ).fetchone() == ("Earlier attempt", None)
    assert name == "ValueError"
    assert message == "Injected preliminary failure"
    assert json.loads(diagnostics) == {"web": failure}


@pytest.mark.parametrize("error", [RuntimeError("Worker died <script>"), None])
def test_sse_failure_replays_and_survives_restart(job, error):
    result_path, info = job
    events = [(b"stage", "apitof")]
    if error:
        events.append(error)
    info["aiter"] = References(events)
    stream = read_stream()
    assert "event: failure" in stream
    assert "Simulation failed" in stream
    assert 'data-status="failed"' in stream
    assert stream.endswith("event: done\r\n\r\n")
    assert info["status"] == "failed"
    failure = json.loads(failure_path(result_path).read_text())
    assert failure["stage"] == "apitof"
    assert set(result_path.iterdir()) == {failure_path(result_path)}
    if error:
        assert "Worker died &lt;script&gt;" in stream
        assert "Worker died <script>" not in stream
    else:
        assert "without a final result" in failure["message"]
    assert read_stream() == stream

    # Simulate a server restart: restore the job from its durable diagnostics.
    get_status_dict().clear()
    assert read_stream() == stream
    response = run_async(analysis, request("/analysis"))
    assert b"Simulation failed" in response.body
    assert b'data-status="failed"' in response.body


def test_incomplete_output_keeps_partial_results(job):
    result_path, info = job
    paths = DatabasePaths(result_path)
    paths.create()
    paths.duckdb.touch()
    failure = {
        "status": "incomplete",
        "stage": "apitof",
        "job_id": JOB_ID,
        "message": "terminal realizations: 294/1000",
        "time": "2026-10-06T10:00:00+00:00",
        "exception_type": "IncompleteOutputError",
        "traceback": "",
        "result": {"experiment": 1, "cluster": 18},
    }
    failure_path(result_path).write_text(json.dumps(failure))
    info["aiter"] = References([(b"failure", json.dumps(failure))])
    stream = read_stream()
    assert "Simulation output incomplete" in stream
    assert "Partial results" in stream
    assert 'data-status="incomplete"' in stream
    assert 'href="#explorer"' in stream
    assert info["result"] == failure["result"]
    get_status_dict().clear()
    assert read_stream() == stream


def register_events(output_db, events):
    columns = {field.name: [0] * len(events) for field in EVENT_SCHEMA}
    for index, (result_id, realization, event_kind) in enumerate(events):
        columns["result_id"][index] = result_id
        columns["realization_index"][index] = realization
        columns["event_index"][index] = index
        columns["event_kind"][index] = event_kind
    output_db.db.register("_event_archive", pa.table(columns, schema=EVENT_SCHEMA))


def populate_output(output_db, recorded=3, *, collisions=3, fragmented=True):
    existing = output_db.results_query().fetchone()
    if existing is None:
        run = output_db.insert_run(output_db.insert_config("test", {}))
        result = output_db.begin_execution(run, 18, None, [1], recorded=True)
    else:
        result = existing[0]
    events = [(result, realization, 0) for realization in range(3)]
    events += [(result, realization, 1) for realization in range(collisions)]
    events += [(result, realization, 5) for realization in range(min(2, recorded))]
    if recorded == 3:
        events.append((result, 2, 3 if fragmented else 5))
    register_events(output_db, events)
    return Counters(0, 3, 0, 3, 2, np.array([1]))


@pytest.mark.parametrize("recorded", [2, 3])
def test_validate_output_detects_missing_events(recorded, output_db):
    counters = populate_output(output_db, recorded)
    context = {}
    if recorded == 2:
        with pytest.raises(IncompleteOutputError, match="terminal realizations: 2/3"):
            validate_output(output_db, counters, 3, context)
    else:
        validate_output(output_db, counters, 3, context)
    assert context["counts"] == {
        "requested": 3,
        "completed": 3,
        "escapes": 2,
        "fragmentations": 1,
        "collisions": 3,
        "recorded_realizations": 3,
        "recorded_escapes": 2,
        "recorded_fragmentations": recorded - 2,
        "recorded_collisions": 3,
        "terminal_realizations": recorded,
    }


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"collisions": 2}, "recorded collisions: 2/3"),
        ({"fragmented": False}, "recorded fragmentations: 0/1"),
    ],
)
def test_validate_output_detects_missing_event_types(output_db, options, message):
    counters = populate_output(output_db, **options)
    with pytest.raises(IncompleteOutputError, match=message):
        validate_output(output_db, counters, 3, {})


def test_validate_output_compares_requested_count(output_db):
    counters = populate_output(output_db)
    with pytest.raises(IncompleteOutputError, match="completed: 3/4"):
        validate_output(output_db, counters, 4, {})


def test_validate_output_uses_database_scope(output_db):
    counters = Counters(0, 0, 0, 1, 1, np.array([0]))
    config_id = output_db.insert_config("test", {})
    runs = [output_db.insert_run(config_id), output_db.insert_run(config_id)]
    results = [
        output_db.begin_execution(run, 18, None, [1], recorded=True) for run in runs
    ]
    register_events(output_db, [(results[0], 0, 5), (results[1], 0, 0)])
    # A web job owns the whole database, including executions outside the displayed run.
    context = {"run_id": runs[0], "result": {"experiment": runs[0], "cluster": 18}}
    with pytest.raises(IncompleteOutputError, match="recorded realizations: 2/1"):
        validate_output(output_db, counters, 1, context)
    assert context["counts"]["recorded_realizations"] == 2


def test_validate_empty_output(output_db):
    counters = Counters(0, 0, 0, 0, 0, np.array([0]))
    context = {}
    validate_output(output_db, counters, 0, context)
    assert set(context["counts"].values()) == {0}
    with pytest.raises(IncompleteOutputError, match="completed: 0/1"):
        validate_output(output_db, counters, 1, context)


@pytest.mark.parametrize("outcome", ["failed", "incomplete"])
def test_failure_visible_in_browser(page, job, outcome, tmp_path):
    result_path, info = job
    page_errors = []
    page.on("pageerror", lambda error: page_errors.append(error))
    response = run_async(analysis, request("/analysis"))
    failure = {
        "status": outcome,
        "stage": "apitof",
        "job_id": JOB_ID,
        "message": "Injected failure"
        if outcome == "failed"
        else "terminal realizations: 294/1000",
        "time": "2026-10-06T10:00:00+00:00",
        "exception_type": "RuntimeError",
        "traceback": "RuntimeError: test failure",
    }
    if outcome == "incomplete":
        paths = DatabasePaths(result_path)
        paths.create()
        paths.duckdb.touch()
        failure["result"] = {"experiment": 1, "cluster": 18}
    pane = templates.env.get_template("analysis/apitof.html").render(
        iterations=296,
        realizations=1000,
        fragmented=79,
        survived=215,
        ratio=0.215,
        log=[],
    )
    info["aiter"] = References([(b"apitof", pane), (b"failure", json.dumps(failure))])
    stream = read_stream()

    def serve(route):
        path = urlparse(route.request.url).path
        if path.startswith("/static/"):
            asset = VMS_DIR / path.lstrip("/")
            route.fulfill(path=str(asset))
        elif path == "/viewer-components/molecule-pill.js":
            route.fulfill(
                path=files("apitofresview") / "static/components/molecule-pill.js"
            )
        elif path == "/analysis/updates":
            route.fulfill(body=stream, content_type="text/event-stream")
        else:
            route.fulfill(body=response.body, content_type="text/html")

    page.route("http://testserver/**", serve)
    page.goto(f"http://testserver/analysis?jobid={JOB_ID}")
    alert = page.get_by_role("alert")
    expect(alert).to_be_visible()
    expect(alert).to_contain_text(failure["message"])
    expect(page.locator('li[data-tab="simulation"]')).to_have_attribute(
        "data-status", outcome
    )
    expect(page.locator("#status")).to_be_hidden()
    alert.get_by_text("Failure details").click()
    expect(alert).to_contain_text("RuntimeError: test failure")
    page.screenshot(path=str(tmp_path / f"{outcome}.png"))
    assert page_errors == []


def test_cancelled_validation_preserves_interrupted_realizations(output_db):
    populate_output(output_db, recorded=2)
    # The third realization has init/collision events but no terminal event.
    counters = Counters(0, 2, 0, 2, 2, np.array([0]))
    context = {}
    validate_output(output_db, counters, 100, context, cancelled=True)
    assert context["counts"]["recorded_realizations"] == 3
    assert context["counts"]["completed"] == 2
    with pytest.raises(IncompleteOutputError):
        validate_output(output_db, counters, 100, context)
    populate_output(output_db, recorded=1)
    with pytest.raises(IncompleteOutputError, match="terminal realizations"):
        validate_output(output_db, counters, 100, context, cancelled=True)


def test_cancelled_before_simulation_closes_database(monkeypatch, job):
    from types import SimpleNamespace

    from vms.jobs.cancellation import JobCancelled

    result_path, info = job
    closed = []

    def cancelled(context, **arguments):
        context.update(
            stage="apitof",
            db=SimpleNamespace(close=lambda: closed.append(True)),
            counts={"requested": 100, "completed": 0},
        )
        paths = DatabasePaths(result_path)
        paths.create()
        paths.duckdb.touch()
        archive = paths.arrow
        for path in (
            archive,
            paths.parquet,
            Path(f"{archive}.lock"),
            Path(f"{archive}.journal"),
        ):
            path.touch()
        raise JobCancelled
        yield

    monkeypatch.setattr(job_runner, "_run_simulation", cancelled)
    events = list(simulation_events(result_db_path=result_path))
    assert closed == [True]
    assert events[0][0] == b"cancelled"

    async def finish():
        for event, data in events:
            consume_event(info, event, data)
        finish_job(info)

    run_async(finish)
    assert info["status"] == "cancelled"
    assert not result_path.exists()
    assert "failure" not in info
