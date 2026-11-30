"""Test doubles used ONLY for fault injection / determinism inside pytest (TDR F2)."""
import httpx

PUBLIC_IP = "93.184.215.14"  # a globally routable address; never actually contacted (MockTransport)


def resolver_map(mapping: dict[str, list[str]]):
    async def _resolve(host, port):
        if host not in mapping:
            raise OSError(f"no such host {host}")
        return mapping[host]

    return _resolve


class RecordingTransport(httpx.AsyncBaseTransport):
    """Records every request that would have opened a socket."""

    def __init__(self, handler):
        self.handler = handler
        self.requests: list[httpx.Request] = []

    async def handle_async_request(self, request):
        self.requests.append(request)
        return self.handler(request)


class EmitLog:
    def __init__(self):
        self.events = []

    async def __call__(self, level, event_type, summary, metrics=None, payload=None):
        self.events.append({"level": level, "event_type": event_type, "summary": summary, "metrics": metrics, "payload": payload})

    def types(self):
        return [e["event_type"] for e in self.events]


# ------------------------------------------------------------------ pipeline fakes
from app.schemas import SearchResult  # noqa: E402
from app.tools.llm import LLMResult  # noqa: E402


class FakeLLM:
    """Scripted structured outputs keyed by schema class name. Value: instance, list (consumed in
    order) or callable(system, user) -> instance."""

    def __init__(self, script: dict):
        self.script = {k: (list(v) if isinstance(v, list) else v) for k, v in script.items()}
        self.calls = []

    async def generate_structured(self, system_prompt, user_prompt, schema_cls, max_tokens=8000):
        self.calls.append((schema_cls.__name__, system_prompt, user_prompt))
        v = self.script[schema_cls.__name__]
        if isinstance(v, list):
            v = v.pop(0) if len(v) > 1 else v[0]
        if callable(v) and not isinstance(v, schema_cls):
            v = v(system_prompt, user_prompt)
        if isinstance(v, Exception):
            raise v
        return LLMResult(v, 100, 20, "fake")

    def count(self, name):
        return sum(1 for c in self.calls if c[0] == name)


class FakeSearch:
    def __init__(self, by_track: dict | None = None, default=None, fail_tracks=()):
        self.by_track = by_track or {}
        self.default = default or []
        self.fail_tracks = set(fail_tracks)
        self.queries = []

    async def search(self, query, max_results=6, days=None, topic="general", track=""):
        from app.tools.search import SearchError, dedupe_results

        self.queries.append((track, query, days, topic))
        if track in self.fail_tracks or "*" in self.fail_tracks:
            raise SearchError(f"HTTP 500 on track {track}")
        res = self.by_track.get(track, self.default)
        res = res(query) if callable(res) else res
        return dedupe_results([SearchResult(**r) if isinstance(r, dict) else r for r in res])[0]


def sr(url, title="", content="", score=0.5, published_at=None, raw_content=None):
    return SearchResult(url=url, title=title, content=content, score=score, published_at=published_at,
                        raw_content=raw_content, scraped_at="2026-11-29T00:00:00.000Z")


def cand(name, domain, urls, n, d, i, auth=0.5, **kw):
    from app.schemas import CandidateEntity

    return CandidateEntity(canonical_name=name, domain=domain, industry=kw.get("industry", "Software"),
                           hq_location=kw.get("hq", "Somewhere"), summary=f"{name} summary",
                           name_match_score=n, description_alignment_score=d, intent_plausibility_score=i,
                           web_authority_score=auth, supporting_urls=urls, reasoning="test")
