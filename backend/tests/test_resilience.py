"""Failure handling: Tavily 500/429, scraper 403/timeout, Gemini timeout/5xx -> graceful degradation or
retryable FAILED, never a crashed backend."""
import json

import httpx
import httpx2
import pytest
import respx

from app.schemas import TypoCheckSchema
from app.tools.llm import GeminiStructuredClient, LLMClientError
from app.tools.search import SearchError, TavilySearchClient
from tests.conftest import wait_status

TAVILY = "https://api.tavily.com/search"
BODY = {"company_name": "Stripe", "description": "Online payments infrastructure for internet businesses",
        "outreach_intent": "Selling on-call and incident tooling"}


@respx.mock
async def test_tavily_500_retries_once_then_raises():
    route = respx.post(TAVILY).mock(return_value=httpx.Response(500, json={"detail": "boom"}))
    with pytest.raises(SearchError, match="after 2 attempts"):
        await TavilySearchClient("tvly-test-0000000000", backoff=0).search("q")
    assert route.call_count == 2


@respx.mock
async def test_tavily_429_then_success():
    respx.post(TAVILY).mock(side_effect=[httpx.Response(429, json={"detail": "slow down"}),
                                         httpx.Response(200, json={"results": [{"url": "https://a.com", "title": "A", "content": "c"}]})])
    out = await TavilySearchClient("tvly-test-0000000000", backoff=0).search("q")
    assert [r.url for r in out] == ["https://a.com"]


@respx.mock
async def test_tavily_timeout_raises_search_error():
    respx.post(TAVILY).mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(SearchError):
        await TavilySearchClient("tvly-test-0000000000", backoff=0).search("q")


def _gemini(handler):
    return GeminiStructuredClient("AIzaSyTestKey00000000000000000000000000", "gemini-3.5-flash-lite", retry_base_delay=0.0,
                                  http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)))


async def test_gemini_timeout_becomes_llm_error():
    def h(_req):
        raise httpx2.ReadTimeout("deadline")

    with pytest.raises(LLMClientError, match="timeout"):
        await _gemini(h).generate_structured("s", "u", TypoCheckSchema)


async def test_gemini_503_exhausts_bounded_retries():
    calls = {"n": 0}

    def h(_req):
        calls["n"] += 1
        return httpx2.Response(503, json={"error": {"code": 503, "message": "overloaded", "status": "UNAVAILABLE"}})

    with pytest.raises(LLMClientError, match="503"):
        await _gemini(h).generate_structured("s", "u", TypoCheckSchema)
    assert calls["n"] == 4  # 1 + 3 retries (TDR D2 as amended)


async def test_gemini_invalid_json_gets_one_repair_attempt():
    good = {"suspected_typo": False, "canonical_candidate": None, "reasoning": "ok"}
    bodies = iter([{"suspected_typo": "maybe"}, good])
    prompts = []

    def h(req):
        prompts.append(json.loads(req.content)["contents"][0]["parts"][0]["text"])
        return httpx2.Response(200, json={"candidates": [{"content": {"role": "model", "parts": [{"text": json.dumps(next(bodies))}]},
                                                           "finishReason": "STOP"}], "usageMetadata": {"promptTokenCount": 1, "candidatesTokenCount": 1}})

    res = await _gemini(h).generate_structured("s", "u", TypoCheckSchema)
    assert res.repaired and "previous answer was rejected" in prompts[1]


async def test_gemini_safety_block_raises():
    def h(_req):
        return httpx2.Response(200, json={"candidates": [{"content": {"role": "model", "parts": []}, "finishReason": "SAFETY"}]})

    with pytest.raises(LLMClientError, match="blocked"):
        await _gemini(h).generate_structured("s", "u", TypoCheckSchema)


async def test_scraper_403_degrades_and_run_still_completes(api):
    """googlesystems.in answers 403 in the dummy web: N4 must fall back to Tavily content."""
    rid = (await api.post("/api/runs", json={**BODY, "company_name": "Google Systems",
                                            "description": "IT networking vendor in Pune, India"})).json()["run_id"]
    await wait_status(api, rid, {"AWAITING_DISAMBIGUATION"})
    await api.post(f"/api/runs/{rid}/resolve", json={"candidate_id": "E1"})
    run = await wait_status(api, rid, {"COMPLETED", "FAILED"})
    assert run["status"] == "COMPLETED", run["error_reason"]
    deg = [e for e in run["events"] if e["event_type"] == "SCRAPE_DEGRADED"]
    assert deg and deg[0]["metrics"]["status_code"] == 403


async def test_spa_homepage_falls_back(api):
    rid = (await api.post("/api/runs", json={**BODY, "company_name": "Linear", "description": ""})).json()["run_id"]
    run = await wait_status(api, rid, {"COMPLETED", "FAILED", "AWAITING_DISAMBIGUATION"})
    assert run["status"] == "COMPLETED", run
    assert any(e["event_type"] == "SPA_EMPTY_DOM_FALLBACK" for e in run["events"])


async def test_llm_outage_fails_run_then_retry_resumes_from_checkpoint(api, monkeypatch):
    llm = api.orch.services.llm
    original = llm.generate_structured
    state = {"broken": True, "calls": []}

    async def flaky(system, user, schema, max_tokens=8000):
        state["calls"].append(schema.__name__)
        if state["broken"] and schema.__name__ == "SignalExtractionSchema":
            raise LLMClientError("Gemini connection/timeout error: ReadTimeout: deadline")
        return await original(system, user, schema, max_tokens)

    monkeypatch.setattr(llm, "generate_structured", flaky)
    rid = (await api.post("/api/runs", json=BODY)).json()["run_id"]
    run = await wait_status(api, rid, {"FAILED", "COMPLETED"})
    assert run["status"] == "FAILED" and run["last_completed_node"] == "N4" and "ReadTimeout" in run["error_reason"]
    assert run["events"][-1]["event_type"] == "RUN_FAILED" and run["events"][-1]["payload"]["retryable"]
    assert (await api.get("/health")).status_code == 200  # backend still alive

    state["broken"], state["calls"] = False, []
    r = await api.post(f"/api/runs/{rid}/retry")
    assert r.status_code == 202 and r.json()["resume_at"] == "N5"
    run = await wait_status(api, rid, {"COMPLETED", "FAILED"})
    assert run["status"] == "COMPLETED"
    assert "TypoCheckSchema" not in state["calls"] and "CandidateExtractionSchema" not in state["calls"]
    resumed = [e for e in run["events"] if e["event_type"] == "NODE_RESUMED"]
    assert resumed and resumed[0]["payload"]["entering"] == "N5"


async def test_missing_keys_fail_cleanly_with_real_providers(db, monkeypatch):
    """No keys configured: the real default services fail the run with a clear reason, not a crash."""
    import app.telemetry as tel
    from app.agent.orchestrator import Orchestrator
    from app.config import get_settings
    from tests.conftest import make_run

    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("TAVILY_API_KEY", "")
    monkeypatch.chdir("/")  # make sure no backend/.env is picked up
    get_settings.cache_clear()
    tel.emitter = None
    orch = Orchestrator()
    rid = await make_run("QUEUED")
    orch.submit(rid)
    await orch.wait(rid)
    from app import database
    from app.models import Run

    async with database.session() as s:
        r = await s.get(Run, rid)
    assert r.status == "FAILED" and "GEMINI_API_KEY is not configured" in r.error_reason
    get_settings.cache_clear()
