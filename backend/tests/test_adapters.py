"""Integration: Tavily normalisation, URL dedup, date separation, SPA fallback, structured LLM client."""
import httpx
import pytest
import respx

from app.schemas import SearchResult
from app.tools.scraper import SafeScraper, fetch_with_fallback
from app.tools.search import TavilySearchClient, canonicalize_url, dedupe_results
from tests.fakes import PUBLIC_IP, EmitLog, RecordingTransport, resolver_map

LONG_ARTICLE = "<p>" + ("Acme Corp builds precision castings for aerospace customers. " * 20) + "</p>"


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("HTTPS://WWW.Example.COM/News/?utm_source=x&utm_medium=y&id=42#frag", "https://www.example.com/News?id=42"),
        ("https://example.com/a/?ref=hn&fbclid=1&gclid=2&mc_cid=3&mc_eid=4&p=7", "https://example.com/a?p=7"),
        ("https://example.com:443/article/?article=9", "https://example.com/article?article=9"),
        ("http://example.com/", "http://example.com"),
    ],
)
def test_canonicalize_url(raw, expected):
    assert canonicalize_url(raw) == expected


def test_dedupe_keeps_highest_score_and_merges_dates():
    rs = [
        SearchResult(url="https://x.com/a?utm_source=1", content="low", score=0.2, published_at="2026-10-01", scraped_at="t"),
        SearchResult(url="https://X.com/a/", content="high", score=0.9, scraped_at="t"),
        SearchResult(url="https://x.com/b", content="other", score=0.5, scraped_at="t"),
    ]
    kept, dropped = dedupe_results(rs)
    assert dropped == 1 and [k.url for k in kept] == ["https://x.com/a", "https://x.com/b"]
    assert kept[0].content == "high" and kept[0].published_at == "2026-10-01"


@respx.mock
async def test_tavily_normalisation_and_date_separation():
    respx.post("https://api.tavily.com/search").mock(return_value=httpx.Response(200, json={
        "results": [
            {"url": "https://news.site/x/?utm_campaign=a", "title": "T1", "content": "c1", "score": 0.4, "published_date": "Mon, 03 Nov 2026 10:00:00 GMT"},
            {"url": "https://news.site/x", "title": "T1b", "content": "c1b", "score": 0.8},
            {"url": "ftp://bad", "title": "skip", "content": "", "score": 1},
            {"url": "https://co.com/about", "title": "About", "content": "c2", "score": 0.3, "raw_content": "full text"},
        ]
    }))
    client = TavilySearchClient("tvly-test-key-0000000000")
    out = await client.search('"Acme"', max_results=6, track="A")
    assert [r.url for r in out] == ["https://news.site/x", "https://co.com/about"]
    assert out[0].title == "T1b" and out[0].published_at == "Mon, 03 Nov 2026 10:00:00 GMT"
    assert out[1].published_at is None  # general results carry no date; scraped_at is separate
    assert out[1].scraped_at and out[1].raw_content == "full text" and out[0].track == "A"
    sent = respx.calls.last.request
    assert b'"include_raw_content": true' in sent.content


def _scraper(handler):
    t = RecordingTransport(handler)
    return SafeScraper(resolver=resolver_map({"acme.example.com": [PUBLIC_IP], "www.acme.example.com": [PUBLIC_IP]}), transport=t), t


async def test_spa_html_triggers_spa_empty_dom_fallback():
    spa = '<html><head><title>App</title></head><body><div id="root"></div><script src="/main.js"></script></body></html>'
    scraper, t = _scraper(lambda r: httpx.Response(200, html=spa))
    log = EmitLog()
    out = await fetch_with_fallback(scraper, "https://acme.example.com", log, fallback_text="Tavily indexed: Acme makes castings.")
    assert "SPA_EMPTY_DOM_FALLBACK" in log.types()
    assert out.status == "SPA_EMPTY_DOM" and out.origin == "tavily" and out.text.startswith("Tavily indexed")
    # connection pinned to the validated IP, Host header + SNI carry the real hostname
    req = t.requests[0]
    assert req.url.host == PUBLIC_IP and req.headers["host"] == "acme.example.com"
    assert req.extensions.get("sni_hostname") == "acme.example.com"


async def test_scrape_success_extracts_text_links_and_published_meta():
    html = (
        '<html><head><meta property="article:published_time" content="2026-11-02T09:00:00Z">'
        "<title>Acme news</title></head><body><article><h1>Acme</h1>" + LONG_ARTICLE +
        '<a href="/about">About</a><a href="https://other.com/x">x</a></article>'
        "<footer>© 2026 Acme</footer></body></html>"
    )
    scraper, _ = _scraper(lambda r: httpx.Response(200, html=html, headers={"Last-Modified": "Wed, 01 Jan 2020 00:00:00 GMT"}))
    log = EmitLog()
    out = await fetch_with_fallback(scraper, "https://acme.example.com", log)
    assert log.types() == ["SCRAPE_COMPLETED"] and out.origin == "scrape"
    assert "precision castings" in out.text
    assert out.published_at == "2026-11-02"  # from article:published_time, not Last-Modified
    assert "https://acme.example.com/about" in out.links and not any("other.com" in l for l in out.links)


@pytest.mark.parametrize("code", [401, 403, 404, 429, 500, 503])
async def test_http_errors_degrade_to_tavily(code):
    scraper, _ = _scraper(lambda r: httpx.Response(code, text="nope"))
    log = EmitLog()
    out = await fetch_with_fallback(scraper, "https://acme.example.com", log, fallback_text="snippet from tavily")
    assert log.types() == ["SCRAPE_DEGRADED"] and log.events[0]["metrics"]["status_code"] == code
    assert out.status == "DEGRADED" and out.text == "snippet from tavily"


async def test_timeout_degrades():
    def boom(_r):
        raise httpx.ReadTimeout("slow")

    scraper, _ = _scraper(boom)
    log = EmitLog()
    out = await fetch_with_fallback(scraper, "https://acme.example.com", log, fallback_text="")
    assert log.types() == ["SCRAPE_DEGRADED"] and out.origin is None and "timeout" in log.events[0]["summary"]


async def test_body_cap_512kb():
    from app.config import SCRAPE_MAX_BYTES
    from app.tools import scraper as sc

    big = "<html><body><p>" + ("x" * (SCRAPE_MAX_BYTES * 2)) + "</p></body></html>"
    s, _ = _scraper(lambda r: httpx.Response(200, html=big))
    html, _, _ = await s._fetch_html("https://acme.example.com")
    assert len(html.encode()) <= SCRAPE_MAX_BYTES


async def test_llm_client_returns_validated_instance_and_tokens():
    """Structured client against a recorded Gemini generateContent response + transient 429 retry."""
    import json as _json

    import httpx2

    from app.schemas import TypoCheckSchema
    from app.tools.llm import GeminiStructuredClient

    body = {
        "candidates": [{
            "content": {"role": "model", "parts": [{"text": _json.dumps(
                {"suspected_typo": True, "canonical_candidate": "Snowflake", "reasoning": "transposed letters"}
            )}]},
            "finishReason": "STOP",
        }],
        "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 30, "totalTokenCount": 150},
    }
    seen = {"calls": 0}

    def handler(req):
        seen["calls"] += 1
        seen["body"] = _json.loads(req.content)
        if seen["calls"] == 1:
            return httpx2.Response(429, json={"error": {"code": 429, "message": "Quota exceeded", "status": "RESOURCE_EXHAUSTED"}})
        return httpx2.Response(200, json=body)

    client = GeminiStructuredClient(
        "AIzaSyTestKey00000000000000000000000000",
        "gemini-3.5-flash-lite",
        retry_base_delay=0.0,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
    )
    res = await client.generate_structured("sys", "user", TypoCheckSchema)
    assert seen["calls"] == 2
    assert isinstance(res.parsed, TypoCheckSchema) and res.parsed.canonical_candidate == "Snowflake"
    assert (res.input_tokens, res.output_tokens) == (120, 30)
    gen_cfg = seen["body"]["generationConfig"]
    assert "temperature" not in gen_cfg
    assert gen_cfg["responseMimeType"] == "application/json"
    assert "responseJsonSchema" in gen_cfg
