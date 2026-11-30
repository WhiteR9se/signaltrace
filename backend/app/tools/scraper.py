"""SSRF-safe async HTTP client + trafilatura extractor (SRS §5.2, §5.3, Phase 2 task 2).

Hardening beyond the SRS letter (TDR E1-E5, E11):
* every connection is pinned to the IP address that passed validation (no DNS-rebinding TOCTOU);
  TLS SNI and the Host header still carry the real hostname so certificates verify normally;
* any address that is not globally routable is rejected (covers CGNAT 100.64/10, IPv4-mapped IPv6);
* only ports 80/443; body cap applies to *decoded* bytes; only HTML content types are parsed.
"""
from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Optional
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx
import trafilatura

from app.config import (
    MAX_REDIRECTS,
    SCRAPE_CONNECT_TIMEOUT,
    SCRAPE_MAX_BYTES,
    SCRAPE_READ_TIMEOUT,
    SPA_MIN_TEXT_CHARS,
)
from app.models import utcnow_iso

_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f​-‍⁠﻿]")
_REDIRECT_CODES = {301, 302, 303, 307, 308}
_BLOCKED_SUFFIXES = (".local", ".internal", ".localhost")
UA = "Mozilla/5.0 (compatible; SignalTraceBot/1.0; +research-assistant)"

Resolver = Callable[[str, int], Awaitable[list[str]]]


def sanitize_text(text: str) -> str:
    """Strip control characters and zero-width spaces; keep \\n and \\t (SRS §5.4.1)."""
    return _CTRL.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))


class SSRFBlocked(Exception):
    def __init__(self, url: str, reason: str):
        super().__init__(f"SSRF blocked {url}: {reason}")
        self.url = url
        self.reason = reason


class ScrapeDegraded(Exception):
    def __init__(self, url: str, reason: str, status_code: int | None = None):
        super().__init__(f"scrape degraded {url}: {reason}")
        self.url = url
        self.reason = reason
        self.status_code = status_code


@dataclass
class ScrapeResult:
    url: str
    final_url: str
    text: str
    title: str
    published_at: Optional[str]
    scraped_at: str
    spa_empty: bool
    links: list[str] = field(default_factory=list)
    hops: list[str] = field(default_factory=list)


async def _default_resolver(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(info[4][0] for info in infos))


def _ip_is_blocked(ip: ipaddress._BaseAddress) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (
        ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
        or ip.is_multicast or ip.is_unspecified or not ip.is_global
    )


@dataclass
class Target:
    url: str
    scheme: str
    host: str
    port: int
    ip: str


async def validate_url_target(url: str, resolver: Resolver | None = None) -> Target:
    """Raise SSRFBlocked unless the URL points at a public, routable http(s) endpoint."""
    resolver = resolver or _default_resolver
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as e:
        raise SSRFBlocked(url, f"unparseable URL ({e})") from e
    scheme = (parts.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise SSRFBlocked(url, f"scheme '{scheme}' not allowed")
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        raise SSRFBlocked(url, "missing hostname")
    if parts.username or parts.password:
        raise SSRFBlocked(url, "credentials in URL not allowed")
    port = port or (443 if scheme == "https" else 80)
    if port not in (80, 443):
        raise SSRFBlocked(url, f"port {port} not allowed")

    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None

    if literal is not None:
        if _ip_is_blocked(literal):
            raise SSRFBlocked(url, f"IP {literal} is not publicly routable")
        return Target(url, scheme, host, port, str(literal))

    if host == "localhost" or host.endswith(_BLOCKED_SUFFIXES) or "." not in host:
        raise SSRFBlocked(url, f"hostname '{host}' is internal/single-label")
    try:
        ips = await resolver(host, port)
    except (socket.gaierror, OSError) as e:
        raise ScrapeDegraded(url, f"DNS resolution failed: {e}") from e
    if not ips:
        raise ScrapeDegraded(url, "DNS returned no addresses")
    for ip_str in ips:
        ip = ipaddress.ip_address(ip_str.split("%")[0])
        if _ip_is_blocked(ip):
            raise SSRFBlocked(url, f"{host} resolves to non-public IP {ip}")
    return Target(url, scheme, host, port, ips[0].split("%")[0])


def _same_site(host_a: str, host_b: str) -> bool:
    strip = lambda h: h[4:] if h.startswith("www.") else h  # noqa: E731
    return strip(host_a.lower()) == strip(host_b.lower())


def _extract_links(html: str, base_url: str) -> list[str]:
    try:
        import lxml.html

        doc = lxml.html.fromstring(html)
    except Exception:  # noqa: BLE001
        return []
    base_host = urlsplit(base_url).hostname or ""
    out: list[str] = []
    for el in doc.iter("a"):
        href = (el.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        absu = urljoin(base_url, href)
        p = urlsplit(absu)
        if p.scheme in ("http", "https") and _same_site(p.hostname or "", base_host):
            out.append(urlunsplit((p.scheme, p.netloc.lower(), p.path.rstrip("/") or "/", "", "")))
    return list(dict.fromkeys(out))


class SafeScraper:
    def __init__(self, resolver: Resolver | None = None, transport: httpx.AsyncBaseTransport | None = None):
        self.resolver = resolver
        self.transport = transport

    def _client(self) -> httpx.AsyncClient:
        timeout = httpx.Timeout(connect=SCRAPE_CONNECT_TIMEOUT, read=SCRAPE_READ_TIMEOUT, write=SCRAPE_READ_TIMEOUT, pool=SCRAPE_CONNECT_TIMEOUT)
        return httpx.AsyncClient(follow_redirects=False, timeout=timeout, transport=self.transport, trust_env=False)

    async def _fetch_html(self, url: str) -> tuple[str, str, list[str]]:
        hops: list[str] = []
        current = url
        async with self._client() as client:
            for _hop in range(MAX_REDIRECTS + 1):
                t = await validate_url_target(current, self.resolver)  # before any socket opens
                p = urlsplit(current)
                ip_host = f"[{t.ip}]" if ":" in t.ip else t.ip
                default_port = (t.scheme == "https" and t.port == 443) or (t.scheme == "http" and t.port == 80)
                pinned = urlunsplit((t.scheme, ip_host if default_port else f"{ip_host}:{t.port}", p.path or "/", p.query, ""))
                host_header = t.host if default_port else f"{t.host}:{t.port}"
                req = client.build_request(
                    "GET", pinned,
                    headers={"Host": host_header, "User-Agent": UA, "Accept": "text/html,application/xhtml+xml"},
                    extensions={"sni_hostname": t.host} if t.scheme == "https" else {},
                )
                hops.append(current)
                try:
                    resp = await client.send(req, stream=True)
                except httpx.TimeoutException as e:
                    raise ScrapeDegraded(current, f"timeout ({type(e).__name__})") from e
                except httpx.HTTPError as e:  # incl. SSL / connect errors
                    raise ScrapeDegraded(current, f"{type(e).__name__}: {e}") from e
                try:
                    if resp.status_code in _REDIRECT_CODES:
                        loc = resp.headers.get("location")
                        if not loc:
                            raise ScrapeDegraded(current, "redirect without Location", resp.status_code)
                        current = urljoin(current, loc)
                        continue
                    if resp.status_code >= 400:
                        raise ScrapeDegraded(current, f"HTTP {resp.status_code}", resp.status_code)
                    ctype = resp.headers.get("content-type", "text/html").lower()
                    if "html" not in ctype and "xml" not in ctype:
                        raise ScrapeDegraded(current, f"unsupported content-type {ctype}")
                    buf = bytearray()
                    async for chunk in resp.aiter_bytes():  # decoded bytes -> gzip-bomb safe (TDR E5)
                        buf.extend(chunk)
                        if len(buf) >= SCRAPE_MAX_BYTES:
                            del buf[SCRAPE_MAX_BYTES:]
                            break
                    enc = resp.encoding or "utf-8"
                    return buf.decode(enc, errors="replace"), current, hops
                except httpx.TimeoutException as e:
                    raise ScrapeDegraded(current, f"timeout ({type(e).__name__})") from e
                finally:
                    await resp.aclose()
            raise ScrapeDegraded(url, f"more than {MAX_REDIRECTS} redirects")

    async def fetch_and_extract(self, url: str) -> ScrapeResult:
        html, final_url, hops = await self._fetch_html(url)
        doc = trafilatura.bare_extraction(
            html, url=final_url, with_metadata=True, as_dict=True,
            include_comments=False, include_tables=True,
            # metadata/JSON-LD only; no extensive heuristics that read footer copyright years
            date_extraction_params={"extensive_search": False, "original_date": True},
        ) or {}
        text = sanitize_text(doc.get("text") or "").strip()
        title = sanitize_text(doc.get("title") or "").strip()
        # published_at only from article/JSON-LD metadata via trafilatura, never Last-Modified (SRS §5.3.3)
        published = doc.get("date") or None
        return ScrapeResult(
            url=url, final_url=final_url, text=text, title=title, published_at=published,
            scraped_at=utcnow_iso(), spa_empty=len(text) < SPA_MIN_TEXT_CHARS,
            links=_extract_links(html, final_url), hops=hops,
        )


# --------------------------------------------------------------------------- degradation wrapper
Emit = Callable[..., Awaitable[object]]


@dataclass
class FetchOutcome:
    url: str
    text: str
    title: str
    published_at: Optional[str]
    scraped_at: str
    origin: Optional[str]  # "scrape" | "tavily" | None (nothing usable)
    status: str  # OK | SPA_EMPTY_DOM | DEGRADED | SSRF_BLOCKED
    links: list[str] = field(default_factory=list)


async def fetch_with_fallback(
    scraper: SafeScraper, url: str, emit: Emit, fallback_text: str = "", fallback_title: str = "",
    fallback_published: Optional[str] = None, max_chars: int | None = None,
) -> FetchOutcome:
    """Scrape `url`; on HTTP/SSL/timeout errors or an empty SPA DOM fall back to Tavily's indexed
    content for that URL (SRS §5.3.1-2). SSRF blocks are logged at SECURITY level."""
    fb_text = sanitize_text(fallback_text or "").strip()
    fb_origin = "tavily" if fb_text else None
    try:
        res = await scraper.fetch_and_extract(url)
    except SSRFBlocked as e:
        await emit("SECURITY", "SSRF_BLOCKED", f"Blocked request to {e.url}: {e.reason}", payload={"url": e.url, "reason": e.reason})
        return FetchOutcome(url, fb_text[:max_chars] if max_chars else fb_text, fallback_title, fallback_published, utcnow_iso(), fb_origin, "SSRF_BLOCKED")
    except ScrapeDegraded as e:
        await emit(
            "TOOL", "SCRAPE_DEGRADED",
            f"Scrape of {url} degraded ({e.reason}); using {'Tavily indexed content' if fb_text else 'no fallback content'}",
            metrics={"status_code": e.status_code}, payload={"url": url, "reason": e.reason},
        )
        return FetchOutcome(url, fb_text[:max_chars] if max_chars else fb_text, fallback_title, fallback_published, utcnow_iso(), fb_origin, "DEGRADED")

    if res.spa_empty:
        await emit(
            "TOOL", "SPA_EMPTY_DOM_FALLBACK",
            f"Readable text {len(res.text)} chars < {SPA_MIN_TEXT_CHARS} (client-rendered page); using Tavily indexed content",
            metrics={"extracted_chars": len(res.text)}, payload={"url": url},
        )
        text = fb_text or res.text
        return FetchOutcome(url, text[:max_chars] if max_chars else text, res.title or fallback_title,
                            res.published_at or fallback_published, res.scraped_at, fb_origin or ("scrape" if res.text else None),
                            "SPA_EMPTY_DOM", res.links)
    text = res.text[:max_chars] if max_chars else res.text
    await emit(
        "TOOL", "SCRAPE_COMPLETED", f"Scraped {res.final_url} ({len(text)} chars)",
        metrics={"chars": len(text), "redirect_hops": len(res.hops) - 1}, payload={"url": url, "final_url": res.final_url},
    )
    return FetchOutcome(url, text, res.title, res.published_at, res.scraped_at, "scrape", "OK", res.links)
