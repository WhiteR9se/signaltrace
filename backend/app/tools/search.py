"""Tavily async search client + URL canonicaliser (SRS §5.1, Phase 2 task 1)."""
from __future__ import annotations

import asyncio
from typing import Literal, Optional, Protocol
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from tavily import AsyncTavilyClient

from app.config import TAVILY_RETRIES, TAVILY_TIMEOUT
from app.models import utcnow_iso
from app.schemas import SearchResult

_TRACKING_EXACT = {"ref", "fbclid", "gclid", "mc_cid", "mc_eid"}


def canonicalize_url(raw_url: str) -> str:
    parts = urlsplit(raw_url.strip())
    scheme = parts.scheme.lower()
    netloc = parts.netloc.lower()
    if (scheme == "http" and netloc.endswith(":80")) or (scheme == "https" and netloc.endswith(":443")):
        netloc = netloc.rsplit(":", 1)[0]
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_EXACT
    ]
    path = parts.path.rstrip("/")
    return urlunsplit((scheme, netloc, path, urlencode(query, doseq=True), ""))


def dedupe_results(results: list[SearchResult]) -> tuple[list[SearchResult], int]:
    """Deduplicate by canonical URL, keeping the highest-scoring snippet. Returns (kept, dropped)."""
    best: dict[str, SearchResult] = {}
    order: list[str] = []
    for r in results:
        key = canonicalize_url(r.url)
        r = r.model_copy(update={"url": key})
        if key not in best:
            best[key] = r
            order.append(key)
        else:
            cur = best[key]
            winner = r if r.score > cur.score else cur
            # keep any date / raw content either copy had
            best[key] = winner.model_copy(
                update={
                    "published_at": winner.published_at or cur.published_at or r.published_at,
                    "raw_content": winner.raw_content or cur.raw_content or r.raw_content,
                }
            )
    kept = [best[k] for k in order]
    return kept, len(results) - len(kept)


class SearchError(RuntimeError):
    pass


class SearchClient(Protocol):
    async def search(
        self, query: str, max_results: int = 6, days: Optional[int] = None,
        topic: Literal["general", "news"] = "general", track: str = "",
    ) -> list[SearchResult]: ...


class TavilySearchClient:
    def __init__(self, api_key: str, retries: int = TAVILY_RETRIES, backoff: float = 0.5):
        if not api_key:
            raise SearchError("TAVILY_API_KEY is not configured")
        self._client = AsyncTavilyClient(api_key=api_key)
        self.retries = retries
        self.backoff = backoff

    async def search(
        self, query: str, max_results: int = 6, days: Optional[int] = None,
        topic: Literal["general", "news"] = "general", track: str = "",
    ) -> list[SearchResult]:
        kwargs: dict = dict(
            query=query, max_results=max_results, topic=topic,
            include_raw_content=True, search_depth="basic", timeout=TAVILY_TIMEOUT,
        )
        if days is not None:
            kwargs["days"] = days  # only honoured with topic="news" (TDR F3)
        last: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                resp = await asyncio.wait_for(self._client.search(**kwargs), timeout=TAVILY_TIMEOUT + 2)
                break
            except Exception as e:  # noqa: BLE001 — Tavily raises many types; all are retryable once
                last = e
                if attempt < self.retries:
                    await asyncio.sleep(self.backoff * (2**attempt))
        else:
            raise SearchError(f"Tavily search failed after {self.retries + 1} attempts: {type(last).__name__}: {last}")

        scraped_at = utcnow_iso()
        out = [
            SearchResult(
                url=item.get("url", ""),
                title=item.get("title") or "",
                content=item.get("content") or "",
                raw_content=item.get("raw_content"),
                score=float(item.get("score") or 0.0),
                published_at=item.get("published_date") or None,  # never Last-Modified (SRS §5.3.3)
                scraped_at=scraped_at,
                track=track,
            )
            for item in (resp or {}).get("results", [])
            if item.get("url", "").startswith(("http://", "https://"))
        ]
        kept, _ = dedupe_results(out)
        return kept
