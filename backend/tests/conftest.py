import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import database  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.models import Run  # noqa: E402
from app.telemetry import Redactor, TelemetryBus, TelemetryEmitter  # noqa: E402

FAKE_GEMINI = "AIzaSyFAKEFAKEFAKE0123456789abcdefghijk"
FAKE_TAVILY = "tvly-dev-FAKEFAKEFAKE0123456789"


@pytest.fixture
async def db(tmp_path, monkeypatch):
    # TEST_DATABASE_URL=postgresql://... runs the whole suite against Postgres (tables reset per test).
    url = os.environ.get("TEST_DATABASE_URL") or f"sqlite+aiosqlite:///{tmp_path}/test.db"
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    database.init_engine(url)
    if not database.is_sqlite(url):
        await database.drop_all()
    await database.create_all()
    yield url
    await database.dispose()
    get_settings.cache_clear()


@pytest.fixture
def bus():
    return TelemetryBus()


@pytest.fixture
def emitter(bus):
    return TelemetryEmitter(bus, Redactor([FAKE_GEMINI, FAKE_TAVILY]))


async def make_run(status="QUEUED", **kw) -> str:
    async with database.session() as s:
        r = Run(
            input_company_name=kw.pop("company_name", "Stripe"),
            input_description=kw.pop("description", "Payments infrastructure for the internet"),
            input_outreach_intent=kw.pop("intent", "Selling observability tooling"),
            status=status,
            **kw,
        )
        s.add(r)
        await s.commit()
        return r.id


@pytest.fixture
async def api(db, monkeypatch):
    """ASGI client against the real app + an orchestrator wired to keyless dummy providers."""
    import httpx

    import app.telemetry as tel
    from app.agent.orchestrator import Orchestrator, set_orchestrator
    from app.api import routes
    from app.main import create_app
    from tests.dummy_providers import dummy_services

    tel.emitter = None
    orch = Orchestrator(dummy_services())
    set_orchestrator(orch)
    monkeypatch.setattr(routes, "rate_limiter", routes.RateLimiter(1000))
    app = create_app()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        c.orch = orch
        yield c
    await orch.shutdown()
    set_orchestrator(None)


async def wait_status(client, run_id, statuses, timeout=10.0):
    import asyncio

    for _ in range(int(timeout / 0.02)):
        r = (await client.get(f"/api/runs/{run_id}")).json()
        if r["status"] in statuses:
            orch = getattr(client, "orch", None)
            if orch and not set(statuses) & {"QUEUED", "RUNNING"}:
                # the status row is committed slightly before the final event; let the task finish
                await asyncio.wait_for(orch.wait(run_id), timeout)
                r = (await client.get(f"/api/runs/{run_id}")).json()
            return r
        await asyncio.sleep(0.02)
    raise AssertionError(f"run {run_id} stuck in {r['status']}")
