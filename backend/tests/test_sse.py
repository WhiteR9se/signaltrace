"""SSE: Last-Event-ID replay, live incremental delivery, reconnect with zero dropped/duplicate events."""
import asyncio
import json

import pytest

from app.api.routes import telemetry_stream
from tests.conftest import make_run, wait_status

BODY = {"company_name": "Stripe", "description": "Online payments infrastructure for internet businesses",
        "outreach_intent": "Selling on-call and incident tooling"}


def parse_sse(text: str):
    frames = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        f = {}
        for line in block.split("\n"):
            if line.startswith(":") or ":" not in line:
                continue
            k, v = line.split(":", 1)
            f[k] = v.lstrip(" ")
        if f:
            frames.append(f)
    return frames


async def _db_seqs(api, rid):
    return [e["sequence_num"] for e in (await api.get(f"/api/runs/{rid}")).json()["events"]]


async def test_full_replay_frames_and_end(api):
    rid = (await api.post("/api/runs", json=BODY)).json()["run_id"]
    await wait_status(api, rid, {"COMPLETED"})
    frames = parse_sse((await api.get(f"/api/runs/{rid}/stream")).text)
    tele = [f for f in frames if f.get("event") == "telemetry"]
    assert [int(f["id"]) for f in tele] == await _db_seqs(api, rid)
    assert all(json.loads(f["data"])["sequence_num"] == int(f["id"]) for f in tele)
    assert frames[-1]["event"] == "end" and json.loads(frames[-1]["data"])["status"] == "COMPLETED"


async def test_last_event_id_resumes_after_seen_and_beats_after_seq(api):
    rid = (await api.post("/api/runs", json=BODY)).json()["run_id"]
    await wait_status(api, rid, {"COMPLETED"})
    all_seqs = await _db_seqs(api, rid)
    t = (await api.get(f"/api/runs/{rid}/stream?after_seq=2", headers={"Last-Event-ID": "7"})).text
    assert [int(f["id"]) for f in parse_sse(t) if f.get("event") == "telemetry"] == [s for s in all_seqs if s > 7]
    t = (await api.get(f"/api/runs/{rid}/stream?after_seq=2")).text
    assert [int(f["id"]) for f in parse_sse(t) if f.get("event") == "telemetry"] == [s for s in all_seqs if s > 2]


async def test_live_stream_disconnect_and_reconnect_is_gap_free(api, monkeypatch):
    import tests.dummy_providers as dp

    monkeypatch.setattr(dp, "DELAY", 0.03)  # make the run slow enough to interrupt mid-flight
    rid = (await api.post("/api/runs", json=BODY)).json()["run_id"]
    got, first_batch = [], []
    async for frame in telemetry_stream(rid, 0, poll=0.05):
        first_batch.append(frame)
        if len(first_batch) == 6:
            break  # client drops the connection
    got += [int(f["id"]) for f in first_batch]
    status_mid = (await api.get(f"/api/runs/{rid}")).json()["status"]
    assert status_mid in ("QUEUED", "RUNNING")  # we really did disconnect during the run
    async for frame in telemetry_stream(rid, got[-1], poll=0.05):  # reconnect with Last-Event-ID
        if frame["event"] == "end":
            break
        got.append(int(frame["id"]))
    assert got == await _db_seqs(api, rid)
    assert len(got) == len(set(got))


async def test_events_committed_while_subscribing_are_not_lost(db, emitter, bus, monkeypatch):
    """Hammer a run with concurrent emits while a consumer streams it: output must be exactly 1..N."""
    import app.api.routes as routes

    monkeypatch.setattr(routes, "bus", bus)
    monkeypatch.setattr(routes, "_run_finished", lambda rid: _done(rid))
    rid = await make_run("RUNNING")
    state = {"done": False}

    async def _done(_rid):
        return state["done"]

    async def producer():
        for i in range(120):
            await emitter.emit(rid, "N4", "TOOL", "X", f"e{i}")
            if i % 7 == 0:
                await asyncio.sleep(0)
        state["done"] = True

    seen = []

    async def consumer():
        async for f in telemetry_stream(rid, 0, poll=0.01):
            if f["event"] == "end":
                return
            seen.append(int(f["id"]))

    await asyncio.gather(producer(), consumer())
    assert seen == list(range(1, 121))


async def test_queue_overflow_falls_back_to_db_without_gaps(db, emitter, bus, monkeypatch):
    import app.api.routes as routes
    import app.telemetry as tel

    monkeypatch.setattr(tel, "SUBSCRIBER_QUEUE_SIZE", 3)
    monkeypatch.setattr(routes, "bus", bus)
    rid = await make_run("RUNNING")
    state = {"done": False}

    async def _done(_rid):
        return state["done"]

    monkeypatch.setattr(routes, "_run_finished", _done)
    gen = telemetry_stream(rid, 0, poll=0.01)
    seen = []
    await emitter.emit(rid, "N1", "INFO", "X", "first")
    seen.append(int((await gen.__anext__())["id"]))
    for i in range(40):  # burst while the consumer is not reading -> queue overflows
        await emitter.emit(rid, "N1", "INFO", "X", f"b{i}")
    state["done"] = True
    async for f in gen:
        if f["event"] == "end":
            break
        seen.append(int(f["id"]))
    assert seen == list(range(1, 42))


async def test_paused_run_stream_ends_and_resumes_after_resolve(api):
    rid = (await api.post("/api/runs", json={**BODY, "company_name": "Google Systems",
                                            "description": "IT networking vendor in Pune, India"})).json()["run_id"]
    await wait_status(api, rid, {"AWAITING_DISAMBIGUATION"})
    frames = parse_sse((await api.get(f"/api/runs/{rid}/stream")).text)
    assert json.loads(frames[-1]["data"])["status"] == "AWAITING_DISAMBIGUATION"
    last = max(int(f["id"]) for f in frames if f.get("event") == "telemetry")
    assert (await api.post(f"/api/runs/{rid}/resolve", json={"candidate_id": "E1"})).status_code == 202
    await wait_status(api, rid, {"COMPLETED"})
    more = parse_sse((await api.get(f"/api/runs/{rid}/stream", headers={"Last-Event-ID": str(last)})).text)
    ids = [int(f["id"]) for f in more if f.get("event") == "telemetry"]
    assert ids[0] == last + 1 and json.loads(more[-1]["data"])["status"] == "COMPLETED"
