import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import database  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.models import Run  # noqa: E402
from app.telemetry import Redactor, TelemetryBus, TelemetryEmitter  # noqa: E402

FAKE_ANTHROPIC = "sk-ant-api03-FAKEFAKEFAKE-0123456789abcdef"
FAKE_TAVILY = "tvly-dev-FAKEFAKEFAKE0123456789"


@pytest.fixture
async def db(tmp_path, monkeypatch):
    url = f"sqlite+aiosqlite:///{tmp_path}/test.db"
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    database.init_engine(url)
    await database.create_all()
    yield url
    await database.dispose()
    get_settings.cache_clear()


@pytest.fixture
def bus():
    return TelemetryBus()


@pytest.fixture
def emitter(bus):
    return TelemetryEmitter(bus, Redactor([FAKE_ANTHROPIC, FAKE_TAVILY]))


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
