"""Security: telemetry secret redaction (Phase 1), SSRF + injection isolation (Phase 2+)."""
import json

from sqlalchemy import select

from app import database
from app.models import TelemetryEvent
from app.telemetry import REDACTED, Redactor
from tests.conftest import FAKE_ANTHROPIC, FAKE_TAVILY, make_run


async def test_api_keys_masked_in_sqlite_and_sse_queue(db, emitter, bus):
    rid = await make_run("RUNNING")
    sub = bus.subscribe(rid)
    await emitter.emit(
        rid, "N2", "TOOL", "SEARCH_EXECUTED",
        f"called with key={FAKE_TAVILY}",
        metrics={"auth": f"Bearer {FAKE_ANTHROPIC}", "nested": [{"k": FAKE_ANTHROPIC}]},
        payload={"headers": {"x-api-key": FAKE_ANTHROPIC}, "body": f"api_key {FAKE_TAVILY}"},
    )
    live = sub.queue.get_nowait()
    async with database.session() as s:
        row = (await s.scalars(select(TelemetryEvent).where(TelemetryEvent.run_id == rid))).one()
    for blob in (json.dumps(live), row.summary + (row.metrics_json or "") + (row.payload_json or "")):
        assert FAKE_ANTHROPIC not in blob and FAKE_TAVILY not in blob
        assert REDACTED in blob


def test_redactor_generic_patterns_and_empty_secret_guard():
    r = Redactor(["", "short"])  # empty / short configured secrets must not redact everything
    assert r.text("hello world") == "hello world"
    assert r.text("Authorization: Bearer abc.def-ghi") == f"Authorization: {REDACTED}"
    assert REDACTED in r.text("key sk-ant-api03-ZZZZZZZZZZZZ")
    assert REDACTED in r.text("tvly-AAAAAAAAAAAAAAA")


# ------------------------------------------------------------------ SSRF (Phase 2)
import httpx  # noqa: E402
import pytest  # noqa: E402

from app.tools.scraper import SafeScraper, SSRFBlocked, validate_url_target  # noqa: E402
from tests.fakes import PUBLIC_IP, RecordingTransport, resolver_map  # noqa: E402


def _never(_req):
    raise AssertionError("socket would have been opened")


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/", "http://169.254.169.254/latest/meta-data/", "http://10.0.0.1/",
        "http://192.168.1.1/", "http://172.16.0.5/", "http://[::1]/", "http://[fc00::1]/", "http://[fe80::1]/",
        "http://[::ffff:127.0.0.1]/", "http://100.64.0.1/", "http://0.0.0.0/", "http://224.0.0.1/",
        "http://localhost/", "http://printer.local/", "http://svc.internal/", "http://app.localhost/", "http://intranet/",
        "file:///etc/passwd", "gopher://example.com/", "ftp://example.com/", "https://example.com:8443/",
        "http://user:pw@example.com/",
    ],
)
async def test_blocked_targets_never_open_a_socket(url):
    t = RecordingTransport(_never)
    s = SafeScraper(resolver=resolver_map({"example.com": [PUBLIC_IP]}), transport=t)
    with pytest.raises(SSRFBlocked):
        await s.fetch_and_extract(url)
    assert t.requests == []


async def test_hostname_resolving_to_private_ip_is_blocked():
    t = RecordingTransport(_never)
    s = SafeScraper(resolver=resolver_map({"evil.example.com": [PUBLIC_IP, "10.1.2.3"]}), transport=t)
    with pytest.raises(SSRFBlocked, match="non-public"):
        await s.fetch_and_extract("https://evil.example.com/")
    assert t.requests == []


async def test_redirect_to_loopback_is_blocked_before_following():
    def handler(req):
        return httpx.Response(302, headers={"Location": "http://127.0.0.1/admin"})

    t = RecordingTransport(handler)
    s = SafeScraper(resolver=resolver_map({"good.example.com": [PUBLIC_IP]}), transport=t)
    with pytest.raises(SSRFBlocked):
        await s.fetch_and_extract("https://good.example.com/")
    assert len(t.requests) == 1  # only the first public hop ever touched the network


async def test_redirect_to_hostname_rebinding_to_metadata_is_blocked():
    hops = iter([httpx.Response(301, headers={"Location": "https://rebind.example.com/x"})])
    t = RecordingTransport(lambda r: next(hops))
    s = SafeScraper(resolver=resolver_map({"good.example.com": [PUBLIC_IP], "rebind.example.com": ["169.254.169.254"]}), transport=t)
    with pytest.raises(SSRFBlocked):
        await s.fetch_and_extract("https://good.example.com/")
    assert len(t.requests) == 1


async def test_redirect_limit_is_three():
    from app.tools.scraper import ScrapeDegraded

    t = RecordingTransport(lambda r: httpx.Response(302, headers={"Location": "/again"}))
    s = SafeScraper(resolver=resolver_map({"good.example.com": [PUBLIC_IP]}), transport=t)
    with pytest.raises(ScrapeDegraded, match="redirects"):
        await s.fetch_and_extract("https://good.example.com/")
    assert len(t.requests) == 4  # original + 3 followed hops


async def test_ssrf_block_emits_security_event():
    from app.tools.scraper import fetch_with_fallback
    from tests.fakes import EmitLog

    log = EmitLog()
    s = SafeScraper(resolver=resolver_map({}), transport=RecordingTransport(_never))
    out = await fetch_with_fallback(s, "http://169.254.169.254/", log)
    assert log.events[0]["level"] == "SECURITY" and log.events[0]["event_type"] == "SSRF_BLOCKED"
    assert out.status == "SSRF_BLOCKED"


async def test_public_target_validates():
    t = await validate_url_target("https://ok.example.com/a", resolver_map({"ok.example.com": [PUBLIC_IP]}))
    assert t.ip == PUBLIC_IP and t.port == 443
