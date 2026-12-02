"""Keyless dummy providers for end-to-end sanity runs (pytest + tests/dummy_server.py ONLY).

They stand in for Tavily, Gemini and the public web so the real orchestrator, API, SSE stream and
UI can be exercised from first input to final audited draft without API keys. Nothing in app/
imports this module.
"""
from __future__ import annotations

import asyncio
import html
import os
import re

import httpx

from app.schemas import (
    CandidateEntity, CandidateExtractionSchema, ClaimAuditItem, ClaimAuditReportSchema, ExtractedSignal,
    OutreachDraftLLM, SearchResult, SignalExtractionSchema, TypoCheckSchema,
)
from app.tools.llm import LLMResult
from app.tools.scraper import SafeScraper

PUBLIC_IP = "93.184.215.14"
DELAY = float(os.environ.get("DUMMY_DELAY", "0"))
NOW = "2026-11-20"


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", s.lower()).strip()


SCENARIOS = {
    "stripe": dict(name="Stripe", domain="stripe.com", industry="Payments infrastructure", hq="San Francisco, USA"),
    "google systems": dict(name="Google Systems Pvt Ltd", domain="googlesystems.in", industry="IT networking", hq="Pune, India",
                           homonym=dict(name="Google LLC", domain="google.com", industry="Internet services", hq="Mountain View, USA")),
    "linear": dict(name="Linear", domain="linear.app", industry="Developer tools", hq="San Francisco, USA",
                   homonym=dict(name="Linear Technology", domain="analog.com", industry="Semiconductors", hq="Milpitas, USA")),
    "snowflake": dict(name="Snowflake", domain="snowflake.com", industry="Cloud data platform", hq="Bozeman, USA"),
    "apex precision castings": dict(name="Apex Precision Castings", domain="apexcastings.example.com", industry="Metal casting",
                                    hq="Ohio, USA", low_signal=True),
    "xylophone quantum banana 999": dict(fabricated=True),
}
TYPOS = {"sonwflake": "Snowflake", "anthorpic": "Anthropic", "strpie": "Stripe"}


def scenario_for(name: str) -> dict:
    n = _norm(name)
    n = _norm(TYPOS.get(n, n))
    if n in SCENARIOS:
        return SCENARIOS[n]
    for k, v in SCENARIOS.items():
        if not v.get("fabricated") and _norm(v["name"]) == n:
            return v
    slug = re.sub(r"[^a-z0-9]", "", n) or "example"
    return dict(name=name.strip().title(), domain=f"{slug}.example.com", industry="B2B software", hq="Unknown")


def _first_quoted(q: str) -> str:
    m = re.search(r'"([^"]+)"', q)
    return m.group(1) if m else q


def _r(url, title, content, published=None, raw=None, score=0.7) -> SearchResult:
    return SearchResult(url=url, title=title, content=content, raw_content=raw, score=score,
                        published_at=published, scraped_at="2026-11-29T10:00:00.000Z")


class DummySearch:
    async def search(self, query, max_results=6, days=None, topic="general", track=""):
        await asyncio.sleep(DELAY)
        sc = scenario_for(_first_quoted(query))
        if sc.get("fabricated"):
            return [_r("https://en.example.org/xylophone", "Xylophone - musical instrument",
                       "The xylophone is a percussion instrument made of wooden bars.")]
        name, dom = sc["name"], sc["domain"]
        if track in ("A", "B", "C"):
            out = [_r(f"https://{dom}", f"{name} | Official site",
                      f"{name} is a {sc['industry'].lower()} company headquartered in {sc['hq']}."),
                   _r(f"https://www.linkedin.com/company/{dom.split('.')[0]}", f"{name} | LinkedIn",
                      f"{name}. {sc['industry']}. {sc['hq']}.", score=0.5)]
            if sc.get("homonym") and track != "C":
                h = sc["homonym"]
                out.append(_r(f"https://{h['domain']}/about", f"{h['name']} | About",
                              f"{h['name']} is a {h['industry'].lower()} company based in {h['hq']}.", score=0.9))
            return out
        if sc.get("low_signal"):
            return [_r("https://news.example.org/foundry-roundup", "Regional foundry roundup", "Unrelated foundries in Michigan expand capacity.")]
        if track == "TIER_1":
            q = f"{name} announced a partnership with Example Cloud to expand regional data residency options."
            return [_r(f"https://news.example.org/{dom.split('.')[0]}-partnership", f"{name} partners with Example Cloud",
                       q + " The rollout begins next quarter.", published=NOW)]
        if track == "TIER_2":
            q = f"{name} is currently hiring five backend engineers for its platform reliability team."
            return [_r(f"https://jobs.example.org/{dom.split('.')[0]}", f"Careers at {name}", q + " Roles are remote-friendly.")]
        return []


def _page(title: str, body: str, links: list[str] = ()) -> str:
    a = "".join(f'<a href="{l}">{l.strip("/").title()}</a> ' for l in links)
    return f"<html><head><title>{html.escape(title)}</title></head><body><main><article><h1>{html.escape(title)}</h1><p>{html.escape(body)}</p>{a}</article></main></body></html>"


def _site_handler(req: httpx.Request) -> httpx.Response:
    host = req.headers.get("host", "")
    path = req.url.path or "/"
    if host == "linear.app":  # client-rendered SPA -> SPA_EMPTY_DOM_FALLBACK
        return httpx.Response(200, html='<html><body><div id="root"></div><script src="/app.js"></script></body></html>')
    if host == "googlesystems.in":  # blocks bots -> SCRAPE_DEGRADED
        return httpx.Response(403, text="Forbidden")
    sc = next((v for v in SCENARIOS.values() if v.get("domain") == host), None) or dict(name=host, industry="B2B software", hq="Unknown")
    name = sc["name"]
    if path == "/":
        body = (f"{name} helps businesses with {sc['industry'].lower()}. Teams in more than forty countries rely on {name} "
                f"every day. Our engineers focus on reliability, security and fast integrations. ") * 2
        return httpx.Response(200, html=_page(name, body, ["/about", "/capabilities", "/blog/hello"]))
    if path == "/about":
        return httpx.Response(200, html=_page(f"About {name}", f"{name} was founded to serve aerospace and energy OEMs from {sc['hq']}. " * 3))
    if path == "/capabilities":
        return httpx.Response(200, html=_page("Capabilities", "Capabilities: sand casting, investment casting and CNC finishing for parts up to two tonnes. " * 3))
    return httpx.Response(404, text="not found")


def dummy_scraper() -> SafeScraper:
    async def resolve(host, port):
        return [PUBLIC_IP]

    class _T(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            await asyncio.sleep(DELAY)
            return _site_handler(request)

    return SafeScraper(resolver=resolve, transport=_T())


_FENCE = re.compile(r'<untrusted_web_evidence source_id="([^"]+)" url="([^"]+)"([^>]*)>\n(.*?)\n</untrusted_web_evidence>', re.S)


def _blocks(prompt: str):
    for sid, url, attrs, body in _FENCE.findall(prompt):
        a = dict(re.findall(r'(\w+)="([^"]*)"', attrs))
        yield sid, html.unescape(url), a, body


def _line(prompt: str, label: str) -> str:
    m = re.search(rf"{re.escape(label)}\s*(.+)", prompt)
    return m.group(1).strip() if m else ""


FILLER = ("I work with platform teams that want calmer on-call rotations, faster incident triage and fewer noisy alerts. "
          "We plug into existing logging and tracing in an afternoon and give engineers a single timeline of what changed and why. "
          "Two similar companies cut their alert volume by half in their first month without changing their stack. "
          "If it is useful, I can share the short checklist we use to scope a two-week pilot. ")


class DummyLLM:
    async def generate_structured(self, system_prompt, user_prompt, schema_cls, max_tokens=8000):
        await asyncio.sleep(DELAY)
        out = getattr(self, "_" + schema_cls.__name__)(user_prompt)
        return LLMResult(out, 400, 120, "dummy-llm")

    def _TypoCheckSchema(self, p):
        raw = _line(p, "Company name as typed by the rep:")
        fix = TYPOS.get(_norm(raw))
        return TypoCheckSchema(suspected_typo=bool(fix), canonical_candidate=fix,
                               reasoning=f"Letters transposed; description matches {fix}" if fix else "Name looks intentional")

    def _CandidateExtractionSchema(self, p):
        raw = _line(p, "Rep's company name:")
        sc = scenario_for(raw)
        if sc.get("fabricated"):
            return CandidateExtractionSchema(candidates=[])
        urls = [u for _, u, _, _ in _blocks(p)]
        desc = _line(p, "Rep's description:")
        has_desc = desc and desc != "(empty)"
        sup = lambda dom: [u for u in urls if dom in u] or urls[:1]  # noqa: E731
        typo = _norm(raw) in TYPOS
        cands = [CandidateEntity(
            canonical_name=sc["name"], domain=sc["domain"], industry=sc["industry"], hq_location=sc["hq"],
            summary=f"{sc['name']} — {sc['industry']} ({sc['hq']}).", name_match_score=0.85 if typo else 1.0,
            description_alignment_score=0.55 if sc.get("homonym") and has_desc else (0.9 if has_desc else 0.0),
            intent_plausibility_score=0.6 if sc.get("homonym") and has_desc else 0.9,
            web_authority_score=0.6, supporting_urls=sup(sc["domain"]), reasoning="Official domain and LinkedIn page match.")]
        if sc.get("homonym"):
            h = sc["homonym"]
            cands.append(CandidateEntity(
                canonical_name=h["name"], domain=h["domain"], industry=h["industry"], hq_location=h["hq"],
                summary=f"{h['name']} — {h['industry']}.", name_match_score=0.7 if has_desc else 0.6,
                description_alignment_score=0.4 if has_desc else 0.0, intent_plausibility_score=0.55 if has_desc else 0.3,
                web_authority_score=0.95, supporting_urls=sup(h["domain"]), reasoning="Shares the name; different business."))
        return CandidateExtractionSchema(candidates=cands)

    def _SignalExtractionSchema(self, p):
        sigs = []
        for sid, url, a, body in _blocks(p):
            sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", body) if len(s.strip()) > 30 and not s.startswith("TITLE")]
            if not sentences:
                continue
            tier = a.get("tier_hint", "TIER_3_POSITIONING")
            score = {"TIER_1_EVENT": 0.75, "TIER_2_HIRING": 0.9}.get(tier, 0.5)
            sigs.append(ExtractedSignal(tier=tier, title=sentences[0][:60], source_url=url, quote_snippet=sentences[0],
                                        intent_bridge_score=score))
        return SignalExtractionSchema(signals=sigs[:6])

    def _OutreachDraftLLM(self, p):
        name = _line(p, "Canonical company name (use exactly):")
        blocks = list(_blocks(p))
        s1 = blocks[0]
        body = f"Hi there,\nI came across this about {name}: \"{s1[3].rstrip('.')}\" [{s1[0]}]."
        if len(blocks) > 1:
            body += f" I also noticed: \"{blocks[1][3].rstrip('.')}\" [{blocks[1][0]}]."
        if name == "Stripe" and "REMEDIATION REQUIRED" not in p:
            body += f" {name} is clearly scaling its engineering organisation faster than anyone in payments [{s1[0]}]."
        body += " " + FILLER + "Would a short call next week be useful?"
        return OutreachDraftLLM(subject_a=f"{name} and calmer on-call", subject_b=f"Idea for {name}'s platform team",
                                email_body_cited=body,
                                linkedin_note=f"Hi, I saw a public update from {name} and work on on-call tooling for platform teams. Happy to connect.",
                                hook_rationale=f"{s1[0]} ties directly to the outreach intent.")

    def _ClaimAuditReportSchema(self, p):
        quotes = {sid: body for sid, _, _, body in _blocks(p)}
        email = p.split("EMAIL TO AUDIT (cited version):", 1)[1]
        claims = []
        for sent in re.split(r"(?<=[.!?])\s+", email):
            m = re.search(r"\[(S\d+)\]", sent)
            if not m:
                continue
            sid, q = m.group(1), quotes.get(m.group(1), "")
            text = re.sub(r"\s*\[S\d+\]", "", sent).strip()
            supported = q and _norm(q.rstrip(".")) in _norm(text)
            cid = f"C{len(claims) + 1}"
            claims.append(ClaimAuditItem(
                claim_id=cid, claim_text=text, source_id=sid, supporting_quote=q.rstrip(".") if q else None,
                verification_status="SUPPORTED" if supported else "PARTIALLY_SUPPORTED", confidence=0.93 if supported else 0.8,
                action="KEEP" if supported else "REWRITE",
                rationale="Claim repeats the quote verbatim." if supported else "Claim extrapolates beyond the quote (scale/speed not stated)."))
        return ClaimAuditReportSchema(claims=claims)


def dummy_services():
    from app.agent.orchestrator import Services

    return Services(llm=DummyLLM(), search=DummySearch(), scraper=dummy_scraper())
