"""Helpers to drive the full N1-N7 pipeline with scripted fakes (pytest only)."""
import httpx
from sqlalchemy import select

from app import database
from app.agent.orchestrator import Orchestrator, Services
from app.models import Run, TelemetryEvent
from app.schemas import (
    CandidateExtractionSchema, ClaimAuditItem, ClaimAuditReportSchema, ExtractedSignal, OutreachDraftLLM,
    SignalExtractionSchema, TypoCheckSchema,
)
from app.tools.scraper import SafeScraper
from tests.conftest import make_run
from tests.fakes import PUBLIC_IP, FakeLLM, FakeSearch, RecordingTransport, cand, resolver_map, sr

FILLER = ("I lead partnerships at Northwind, where we help platform teams cut incident response time with "
          "unified tracing, log search and alerting that plugs into existing pipelines in an afternoon. "
          "Teams like yours usually come to us when on-call load grows faster than headcount and dashboards "
          "stop telling a coherent story. We would be glad to share how two payments companies reduced "
          "alert noise without changing their stack, and what a two-week pilot looks like in practice. ")


def email(fact_sentence: str) -> str:
    return f"Hi there,\n{fact_sentence} {FILLER}Would a 20-minute call next week be useful?"


HOME_HTML = ("<html><head><title>Acme</title></head><body><main><h1>Acme</h1><p>"
             + "Acme Corp builds payment infrastructure for online businesses worldwide. " * 6
             + "</p><a href='/about'>About</a><a href='/capabilities'>Capabilities</a><a href='/blog/post-1'>Blog</a></main></body></html>")


def scraper(pages: dict | None = None):
    pages = pages or {"/": HOME_HTML}

    def handler(req):
        path = req.url.path or "/"
        if path in pages:
            v = pages[path]
            return v if isinstance(v, httpx.Response) else httpx.Response(200, html=v)
        return httpx.Response(404, text="no")

    t = RecordingTransport(handler)
    return SafeScraper(resolver=resolver_map({"acme.com": [PUBLIC_IP], "www.acme.com": [PUBLIC_IP]}), transport=t), t


HIRING_URL = "https://jobs.example.org/acme"
HIRING_QUOTE = "The company is currently hiring five backend engineers."
NEWS_URL = "https://news.example.org/acme-series-b"
NEWS_QUOTE = "Acme raised a $40 million Series B led by Example Ventures."


def default_search(t1=None, t2=None):
    acme = "https://acme.com"
    return FakeSearch(by_track={
        "A": [sr(acme, "Acme payments", "Acme Corp builds payment infrastructure.")],
        "B": [sr(acme, "Acme payments", "Acme Corp builds payment infrastructure.")],
        "C": [sr("https://www.linkedin.com/company/acme", "Acme | LinkedIn", "Acme Corp payment infrastructure")],
        "TIER_1": t1 if t1 is not None else [sr(NEWS_URL, "Acme raises Series B", NEWS_QUOTE + " The round closes in November.", published_at="2026-11-02")],
        "TIER_2": t2 if t2 is not None else [sr(HIRING_URL, "Careers at Acme", "Acme careers page. " + HIRING_QUOTE)],
    })


def llm_script(drafts, audits, signals=None, typo=None):
    return {
        "TypoCheckSchema": typo or TypoCheckSchema(suspected_typo=False, canonical_candidate=None, reasoning="ok"),
        "CandidateExtractionSchema": CandidateExtractionSchema(candidates=[
            cand("Acme", "acme.com", ["https://acme.com", "https://www.linkedin.com/company/acme"], 1.0, 0.9, 0.9, auth=0.9)]),
        "SignalExtractionSchema": signals or SignalExtractionSchema(signals=[
            ExtractedSignal(tier="TIER_2_HIRING", title="Hiring backend engineers", source_url=HIRING_URL, quote_snippet=HIRING_QUOTE, intent_bridge_score=0.9),
            ExtractedSignal(tier="TIER_1_EVENT", title="Series B", source_url=NEWS_URL, quote_snippet=NEWS_QUOTE, intent_bridge_score=0.5),
        ]),
        "OutreachDraftLLM": drafts,
        "ClaimAuditReportSchema": audits,
    }


def draft(body, note="Saw Acme is hiring backend engineers. Would love to connect.") -> OutreachDraftLLM:
    return OutreachDraftLLM(subject_a="Acme backend hiring", subject_b="Question on on-call", email_body_cited=body,
                            linkedin_note=note, hook_rationale="Hiring signal maps to on-call load.")


def claim(cid, text, sid, quote, status, conf=0.9):
    action = {"SUPPORTED": "KEEP", "PARTIALLY_SUPPORTED": "REWRITE", "UNSUPPORTED": "REMOVE"}[status]
    return ClaimAuditItem(claim_id=cid, claim_text=text, source_id=sid, supporting_quote=quote,
                          verification_status=status, confidence=conf, action=action, rationale="test")


async def run_pipeline(emitter, llm, search=None, scraper_t=None, **inputs):
    s, t = scraper_t or scraper()
    orch = Orchestrator(Services(llm, search or default_search(), s), emitter=emitter)
    inputs.setdefault("company_name", "Acme")
    inputs.setdefault("description", "Payment infrastructure for online businesses")
    rid = await make_run("QUEUED", **inputs)
    orch.submit(rid)
    await orch.wait(rid)
    return await load(rid) + (orch, t)


async def load(rid):
    async with database.session() as s:
        run = await s.get(Run, rid)
        evs = (await s.scalars(select(TelemetryEvent).where(TelemetryEvent.run_id == rid).order_by(TelemetryEvent.sequence_num))).all()
    return run, [e.event_type for e in evs], evs
