"""API: 201/202 contracts, 404 unknown ids, 409 invalid transitions, 422 validation, 401/429 guards."""
import pytest

from tests.conftest import wait_status

BODY = {"company_name": "Stripe", "description": "Online payments infrastructure for internet businesses",
        "outreach_intent": "Selling on-call and incident tooling"}


async def test_health(api):
    assert (await api.get("/health")).json() == {"status": "ok"}


async def test_create_list_get_and_complete(api):
    r = await api.post("/api/runs", json=BODY)
    assert r.status_code == 201
    j = r.json()
    assert j["status"] == "QUEUED" and j["stream_url"] == f"/api/runs/{j['run_id']}/stream"
    done = await wait_status(api, j["run_id"], {"COMPLETED", "FAILED"})
    assert done["status"] == "COMPLETED", done["error_reason"]
    assert done["resolved_entity"]["canonical_name"] == "Stripe"
    assert done["output"]["evidence_alignment_score"] == 1.0
    assert done["events"][0]["event_type"] == "RUN_QUEUED" and done["events"][-1]["event_type"] == "RUN_COMPLETED"
    lst = (await api.get("/api/runs")).json()
    assert lst["total"] == 1 and lst["items"][0]["id"] == j["run_id"] and lst["counts"] == {"COMPLETED": 1}


async def test_list_ordering_and_pagination(api):
    ids = []
    for n in ("Linear", "Stripe", "Xylophone Quantum Banana 999"):
        ids.append((await api.post("/api/runs", json={**BODY, "company_name": n, "description": ""})).json()["run_id"])
    for i in ids:
        await wait_status(api, i, {"COMPLETED", "UNVERIFIABLE_ENTITY", "AWAITING_DISAMBIGUATION", "FAILED"})
    page = (await api.get("/api/runs?limit=2&offset=0")).json()
    assert [x["id"] for x in page["items"]] == ids[::-1][:2] and page["total"] == 3
    assert (await api.get("/api/runs?limit=2&offset=2")).json()["items"][0]["id"] == ids[0]


async def test_unknown_ids_404(api):
    for method, path in [("get", "/api/runs/nope"), ("get", "/api/runs/nope/stream"),
                         ("post", "/api/runs/nope/retry"), ("post", "/api/runs/nope/resolve")]:
        kw = {"json": {"candidate_id": "E1"}} if path.endswith("resolve") else {}
        r = await getattr(api, method)(path, **kw)
        assert r.status_code == 404 and r.json()["code"] == "RUN_NOT_FOUND", path


@pytest.mark.parametrize("body", [
    {"description": "x", "outreach_intent": "Selling things"},                       # missing company
    {"company_name": "", "outreach_intent": "Selling things"},                       # empty
    {"company_name": "x" * 121, "outreach_intent": "Selling things"},                # > 120
    {"company_name": "Acme", "outreach_intent": "Hi"},                               # < 5
    {"company_name": "Acme", "outreach_intent": "Selling", "description": "d" * 501},
    {"company_name": "   ", "outreach_intent": "Selling things"},                    # blank after strip
    {"company_name": "Acme", "outreach_intent": "Selling things", "extra": 1},       # unknown field
])
async def test_validation_422(api, body):
    r = await api.post("/api/runs", json=body)
    assert r.status_code == 422 and r.json()["code"] == "VALIDATION_ERROR"


async def test_resolve_and_retry_409_on_wrong_state(api):
    rid = (await api.post("/api/runs", json=BODY)).json()["run_id"]
    await wait_status(api, rid, {"COMPLETED"})
    r = await api.post(f"/api/runs/{rid}/resolve", json={"candidate_id": "E1"})
    assert r.status_code == 409 and r.json()["code"] == "INVALID_STATE"
    r = await api.post(f"/api/runs/{rid}/retry")
    assert r.status_code == 409


async def test_resolve_bad_candidate_422(api):
    rid = (await api.post("/api/runs", json={**BODY, "company_name": "Google Systems",
                                            "description": "IT networking vendor in Pune, India"})).json()["run_id"]
    await wait_status(api, rid, {"AWAITING_DISAMBIGUATION"})
    assert (await api.post(f"/api/runs/{rid}/resolve", json={"candidate_id": "E9"})).json()["code"] == "UNKNOWN_CANDIDATE"
    assert (await api.post(f"/api/runs/{rid}/resolve", json={"candidate_id": "zzz"})).status_code == 422


async def test_access_token_guard(api, monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("ACCESS_TOKEN", "s3cret-token-value")
    get_settings.cache_clear()
    assert (await api.get("/api/runs")).status_code == 401
    assert (await api.get("/api/runs", headers={"X-Access-Token": "wrong"})).status_code == 401
    assert (await api.get("/api/runs", headers={"X-Access-Token": "s3cret-token-value"})).status_code == 200
    assert (await api.get("/api/runs?token=s3cret-token-value")).status_code == 200  # EventSource cannot set headers
    assert (await api.get("/health")).status_code == 200
    get_settings.cache_clear()


async def test_rate_limit_and_pending_cap(api, monkeypatch):
    from app.api import routes
    from app.config import MAX_PENDING_RUNS

    monkeypatch.setattr(routes, "rate_limiter", routes.RateLimiter(2))
    assert (await api.post("/api/runs", json=BODY)).status_code == 201
    assert (await api.post("/api/runs", json=BODY)).status_code == 201
    r = await api.post("/api/runs", json=BODY)
    assert r.status_code == 429 and r.json()["code"] == "RATE_LIMITED"

    monkeypatch.setattr(routes, "rate_limiter", routes.RateLimiter(1000))
    monkeypatch.setattr(api.orch, "pending", lambda: MAX_PENDING_RUNS)
    r = await api.post("/api/runs", json=BODY)
    assert r.status_code == 429 and r.json()["code"] == "TOO_MANY_PENDING_RUNS"


async def test_responses_never_contain_secrets(api, monkeypatch):
    from app.config import get_settings
    from tests.conftest import FAKE_GEMINI, FAKE_TAVILY

    monkeypatch.setenv("GEMINI_API_KEY", FAKE_GEMINI)
    monkeypatch.setenv("TAVILY_API_KEY", FAKE_TAVILY)
    get_settings.cache_clear()
    import app.telemetry as tel

    tel.emitter = None
    rid = (await api.post("/api/runs", json={**BODY, "outreach_intent": f"Leak test {FAKE_GEMINI} {FAKE_TAVILY}"})).json()["run_id"]
    await wait_status(api, rid, {"COMPLETED", "FAILED"})
    responses = [(await api.get(f"/api/runs/{rid}")).text, (await api.get("/api/runs")).text,
                 (await api.get(f"/api/runs/{rid}/stream")).text]
    for b in responses:
        assert FAKE_GEMINI not in b and FAKE_TAVILY not in b
    assert "[REDACTED_SECRET]" in responses[0]
    get_settings.cache_clear()


async def test_cors_allows_configured_and_preview_origins_only(db, monkeypatch):
    """Plan A: Vercel frontend on another origin. Exact origin + optional preview regex; nothing else."""
    import httpx

    from app.config import get_settings
    from app.main import create_app

    monkeypatch.setenv("CORS_ORIGINS", "https://signaltrace.vercel.app")
    monkeypatch.setenv("CORS_ORIGIN_REGEX", r"https://signaltrace-[a-z0-9-]+\.vercel\.app")
    get_settings.cache_clear()
    app = create_app()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        def pre(origin):
            return c.options("/api/runs", headers={"Origin": origin, "Access-Control-Request-Method": "POST",
                                                   "Access-Control-Request-Headers": "content-type,x-access-token"})
        for ok in ("https://signaltrace.vercel.app", "https://signaltrace-git-main-abc123.vercel.app"):
            r = await pre(ok)
            assert r.headers.get("access-control-allow-origin") == ok
        for bad in ("https://evil.vercel.app", "https://signaltrace.vercel.app.evil.com", "http://localhost:5173"):
            assert "access-control-allow-origin" not in (await pre(bad)).headers
    get_settings.cache_clear()
