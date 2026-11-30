"""Nodes N1-N7 (SRS §4)."""
from __future__ import annotations

import asyncio
import difflib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional
from urllib.parse import urlsplit

from app.agent import prompts
from app.agent.scoring import compute_candidate_score, evaluate_entity_gate, is_sparse
from app.config import (
    CONFIDENT_LOCK_SCORE,
    DISAMBIGUATION_MARGIN,
    MIN_VIABLE_SCORE,
    SPARSE_WEIGHTS,
    STANDARD_WEIGHTS,
    TIE_BREAKER_DELTA,
    TRACK_AB_MAX_RESULTS,
    TRACK_C_MAX_RESULTS,
    TYPO_SIMILARITY_MIN,
)
from app.schemas import (
    CandidateExtractionSchema,
    InputProfile,
    ScoredCandidate,
    SearchResult,
    TypoCheckSchema,
)
from app.tools.search import SearchError, canonicalize_url, dedupe_results


class NodeFailure(RuntimeError):
    """Infrastructure/contract failure -> run FAILED (retryable)."""


@dataclass
class NodeContext:
    run_id: str
    node: str
    emit_fn: Callable[..., Awaitable[dict]]
    llm: Any
    search: Any
    scraper: Any
    tokens: int = 0
    edge_cases: list[str] = field(default_factory=list)

    async def emit(self, level: str, event_type: str, summary: str, metrics: dict | None = None, payload: Any = None) -> dict:
        return await self.emit_fn(self.run_id, self.node, level, event_type, summary, metrics=metrics, payload=payload)

    def edge(self, code: str) -> None:
        if code not in self.edge_cases:
            self.edge_cases.append(code)

    async def llm_call(self, system: str, user: str, schema, event_type: str | None = None, max_tokens: int = 8000):
        res = await self.llm.generate_structured(system, user, schema, max_tokens=max_tokens)
        self.tokens += res.total_tokens
        return res


# ============================================================================ N1
_SUFFIX_RE = re.compile(
    r"(?:[\s,]+(?:pvt\.?\s*ltd\.?|private\s+limited|inc\.?|ltd\.?|llc\.?|corp\.?|gmbh))+\s*$",
    re.IGNORECASE,
)
_STOPWORDS = set(
    "a an and are as at be by for from has have in into is it its of on or our that the their them they this to "
    "was we with you your company companies firm based provider providers business businesses offering offers "
    "who which what makes building builds build".split()
)


def strip_suffixes(name: str) -> str:
    prev = None
    cur = " ".join(name.split())
    while prev != cur:
        prev = cur
        cur = _SUFFIX_RE.sub("", cur).strip(" ,.")
    return cur or " ".join(name.split())


def context_keywords(description: str, limit: int = 4) -> list[str]:
    out: list[str] = []
    for tok in re.findall(r"[A-Za-z][A-Za-z0-9+.\-]*", description):
        t = tok.strip(".-").lower()
        if len(t) < 3 or t in _STOPWORDS or t in out:
            continue
        out.append(t)
        if len(out) == limit:
            break
    return out


def _q(s: str) -> str:
    """Strip characters that would break out of a quoted search phrase (TDR E9)."""
    return re.sub(r'["\\]', "", s).strip()


async def run_node_1(ctx: NodeContext, company_name: str, description: str, intent: str) -> InputProfile:
    raw = " ".join(company_name.split())
    desc = (description or "").strip()
    stem = strip_suffixes(raw)
    sparse = is_sparse(desc)
    profile = InputProfile(
        raw_name=raw, clean_stem=stem, description=desc, outreach_intent=intent,
        is_sparse_description=sparse, context_keywords=[] if sparse else context_keywords(desc),
    )
    if not sparse:
        res = await ctx.llm_call(
            prompts.TYPO_SYSTEM,
            f"Company name as typed by the rep: {raw}\nDescription from the rep: {desc}\n"
            "Is the company name a misspelling of a specific real organisation that the description points to?",
            TypoCheckSchema, max_tokens=2000,
        )
        tc: TypoCheckSchema = res.parsed
        sim = None
        if tc.canonical_candidate:
            sim = round(difflib.SequenceMatcher(None, raw.lower(), tc.canonical_candidate.lower()).ratio(), 4)
        flagged = bool(
            tc.suspected_typo and tc.canonical_candidate and sim is not None and sim >= TYPO_SIMILARITY_MIN
            and tc.canonical_candidate.strip().lower() != raw.lower()
        )
        profile.suspected_typo = flagged
        profile.canonical_candidate = tc.canonical_candidate.strip() if flagged else None
        profile.typo_similarity = sim
        profile.typo_reasoning = tc.reasoning
        await ctx.emit(
            "LLM", "TYPO_CHECKED",
            (f"Possible misspelling: '{raw}' -> '{tc.canonical_candidate}' (similarity {sim:.2f})" if flagged
             else f"No spelling anomaly accepted (LLM suspected={tc.suspected_typo}, similarity={sim})"),
            metrics={"similarity": sim, "threshold": TYPO_SIMILARITY_MIN, "tokens": res.total_tokens},
            payload=tc.model_dump(),
        )
    else:
        ctx.edge("EC-2")
        await ctx.emit(
            "DECISION", "SPARSE_DISCOVERY_MODE",
            f"Description is {len(desc)} chars (< 15): sparse weights {SPARSE_WEIGHTS} active; typo check skipped",
            metrics={"description_chars": len(desc), "weights": dict(zip(("name", "desc", "intent"), SPARSE_WEIGHTS))},
        )
    w = SPARSE_WEIGHTS if sparse else STANDARD_WEIGHTS
    await ctx.emit(
        "INFO", "INPUT_PROFILED",
        f"Input profiled: {'sparse' if sparse else 'standard'} weights active; clean stem '{stem}'",
        metrics={"is_sparse_description": sparse, "weights": dict(zip(("name", "desc", "intent"), w))},
        payload=profile.model_dump(),
    )
    return profile


# ============================================================================ N2
def build_queries(p: InputProfile) -> list[tuple[str, str, int]]:
    kw = " ".join(p.context_keywords)
    q = []
    q.append(("A", f'"{_q(p.raw_name)}" {kw}'.strip(), TRACK_AB_MAX_RESULTS))
    if p.suspected_typo and p.canonical_candidate:
        q.append(("B", f'"{_q(p.canonical_candidate)}" {kw}'.strip(), TRACK_AB_MAX_RESULTS))
    elif len(p.clean_stem.split()) <= 2:
        q.append(("B", f'"{_q(p.clean_stem)}" {kw} -wikipedia'.replace("  ", " ").strip(), TRACK_AB_MAX_RESULTS))
    q.append(("C", f'"{_q(p.best_name)}" official website OR site:linkedin.com/company', TRACK_C_MAX_RESULTS))
    return q


async def run_node_2(ctx: NodeContext, p: InputProfile) -> list[SearchResult]:
    queries = build_queries(p)

    async def one(track: str, query: str, n: int):
        try:
            res = await ctx.search.search(query, max_results=n, track=track)
            await ctx.emit("TOOL", "SEARCH_EXECUTED", f'Track {track} Tavily: {query} ({len(res)} hits)',
                           metrics={"track": track, "hits": len(res)},
                           payload={"query": query, "urls": [r.url for r in res]})
            return res
        except SearchError as e:
            await ctx.emit("TOOL", "SEARCH_FAILED", f"Track {track} search failed: {e}", metrics={"track": track}, payload={"query": query})
            return None

    outs = await asyncio.gather(*(one(*q) for q in queries))
    if all(o is None for o in outs):
        raise NodeFailure("All entity-discovery search tracks failed (infrastructure error, not an unverifiable entity)")
    merged = [r for o in outs if o for r in o]
    kept, dropped = dedupe_results(merged)
    await ctx.emit("INFO", "URLS_DEDUPLICATED", f"{len(merged)} results -> {len(kept)} unique canonical URLs",
                   metrics={"before": len(merged), "after": len(kept), "dropped": dropped})
    return kept


# ============================================================================ N3
def _host(url: str) -> str:
    h = (urlsplit(url).hostname or "").lower()
    return h[4:] if h.startswith("www.") else h


_DOMAIN_RE = re.compile(r"^(?=.{4,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


def clean_domain(d: str | None) -> str | None:
    if not d:
        return None
    d = d.strip().lower()
    if "://" in d:
        d = urlsplit(d).hostname or ""
    d = d.split("/")[0].split(":")[0].rstrip(".")
    if d.startswith("www."):
        d = d[4:]
    return d if _DOMAIN_RE.match(d) else None


def domain_in_evidence(domain: str, urls: list[str]) -> bool:
    return any(_host(u) == domain or _host(u).endswith("." + domain) for u in urls)


def _norm_name(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", strip_suffixes(s).lower()).strip()


def is_correction(raw: str, canonical: str) -> bool:
    a, b = _norm_name(raw), _norm_name(canonical)
    if not a or not b or a == b:
        return False
    ta, tb = a.split(), b.split()
    contains = all(t in tb for t in ta) or all(t in ta for t in tb)
    return not contains


def evidence_blocks(results: list[SearchResult], per_doc_chars: int = 1200) -> tuple[str, bool]:
    blocks, escaped_any = [], False
    for i, r in enumerate(results, 1):
        body = f"TITLE: {r.title}\n{r.content}"
        if r.raw_content:
            body += "\nPAGE EXCERPT: " + r.raw_content[:per_doc_chars]
        b, esc = prompts.fence(f"R{i}", body, r.url)
        escaped_any |= esc
        blocks.append(b)
    return "\n\n".join(blocks), escaped_any


@dataclass
class N3Outcome:
    route: str
    candidates: list[ScoredCandidate]
    resolved: Optional[ScoredCandidate]
    gate: dict


async def run_node_3(ctx: NodeContext, p: InputProfile, results: list[SearchResult]) -> N3Outcome:
    urls = [r.url for r in results]
    url_set = set(urls)
    cands: list[dict] = []
    if results:
        ev, escaped = evidence_blocks(results)
        if escaped:
            await ctx.emit("SECURITY", "INJECTION_FENCE_ESCAPED", "Escaped fence-tag sequences found inside web evidence")
        hyp = f"\nSpelling hypothesis from input profiler: '{p.canonical_candidate}'" if p.suspected_typo else ""
        res = await ctx.llm_call(
            prompts.CANDIDATE_SYSTEM,
            f"Rep's company name: {p.raw_name}{hyp}\nRep's description: {p.description or '(empty)'}\n"
            f"Rep's outreach intent: {p.outreach_intent}\n\nEVIDENCE:\n{ev}",
            CandidateExtractionSchema, max_tokens=8000,
        )
        extracted: CandidateExtractionSchema = res.parsed
        seen = set()
        for c in extracted.candidates[:4]:
            key = _norm_name(c.canonical_name)
            if key in seen:
                continue
            seen.add(key)
            sup = [canonicalize_url(u) for u in c.supporting_urls]
            sup = [u for u in dict.fromkeys(sup) if u in url_set]
            if not sup:
                await ctx.emit("DECISION", "CANDIDATE_DISCARDED",
                               f"Discarded '{c.canonical_name}': no supporting URL from retrieved evidence (fabrication guard)",
                               payload=c.model_dump())
                continue
            dom = clean_domain(c.domain)
            if dom and not domain_in_evidence(dom, urls):
                await ctx.emit("SECURITY", "DOMAIN_UNVERIFIED",
                               f"Domain '{dom}' for {c.canonical_name} does not appear in any retrieved URL; it will not be scraped",
                               payload={"domain": dom})
                dom = None
            d = c.model_dump()
            d.update(domain=dom, supporting_urls=sup)
            if not p.description:
                d["description_alignment_score"] = 0.0  # TDR A9
            d["s_total"] = compute_candidate_score(d, p.is_sparse_description, description_empty=not p.description)
            cands.append(d)

    gate = evaluate_entity_gate(cands)
    for i, c in enumerate(gate.ordered, 1):
        c["candidate_id"] = f"E{i}"
    for rj, c in zip(gate.rejections, gate.ordered[1:]):
        rj["candidate_id"] = c["candidate_id"]
    w = SPARSE_WEIGHTS if p.is_sparse_description else STANDARD_WEIGHTS
    gate_info = {
        "route": gate.route, "margin": gate.margin, "tie_break_applied": gate.tie_break_applied, "reason": gate.reason,
        "weights": dict(zip(("name", "desc", "intent"), w)),
        "thresholds": {"MIN_VIABLE_SCORE": MIN_VIABLE_SCORE, "CONFIDENT_LOCK_SCORE": CONFIDENT_LOCK_SCORE,
                       "DISAMBIGUATION_MARGIN": DISAMBIGUATION_MARGIN, "TIE_BREAKER_DELTA": TIE_BREAKER_DELTA},
        "rejections": gate.rejections,
    }
    await ctx.emit(
        "LLM", "CANDIDATES_SCORED",
        f"Clustered {len(gate.ordered)} entities; " + (
            ", ".join(f"{c['canonical_name']} {c['s_total']:.4f}" for c in gate.ordered) or "none"),
        metrics={"n": len(gate.ordered), "margin": gate.margin, "top_score": gate.ordered[0]["s_total"] if gate.ordered else None},
        payload={"formula": f"S_total = round({w[0]}*S_name + {w[1]}*S_desc + {w[2]}*S_intent, 4); S_auth tie-break only",
                 "candidates": [{k: c[k] for k in ("candidate_id", "canonical_name", "domain", "name_match_score",
                                                   "description_alignment_score", "intent_plausibility_score",
                                                   "web_authority_score", "s_total")} for c in gate.ordered],
                 "gate": gate_info},
    )
    scored = [ScoredCandidate(**c) for c in gate.ordered]

    if gate.route == "UNVERIFIABLE_ENTITY":
        ctx.edge("EC-5")
        await ctx.emit("HALT", "CIRCUIT_BREAKER_TRIGGERED",
                       f"{gate.reason} -> UNVERIFIABLE_ENTITY; no draft will be generated", metrics={"n": len(scored)}, payload=gate_info)
        return N3Outcome("UNVERIFIABLE_ENTITY", scored, None, gate_info)

    if gate.route == "AWAITING_DISAMBIGUATION":
        if len(scored) >= 2:
            ctx.edge("EC-1")
        await ctx.emit("HALT", "DISAMBIGUATION_REQUIRED", f"{gate.reason} -> Awaiting human selection",
                       metrics={"margin": gate.margin, "top_score": scored[0].s_total}, payload=gate_info)
        return N3Outcome("AWAITING_DISAMBIGUATION", scored, None, gate_info)

    top = scored[0]
    for rj, c in zip(gate.rejections, scored[1:]):
        c.rejection_reason = rj["reason"]
        ctx.edge("EC-1")
        await ctx.emit("DECISION", "HOMONYM_REJECTED",
                       f"Rejected {c.canonical_name} ({c.s_total:.4f}; gap {rj['gap_to_top']:.4f}): {rj['reason']}",
                       metrics={"s_total": c.s_total, "gap_to_top": rj["gap_to_top"], "margin_deficit": rj["margin_deficit"]},
                       payload=rj)
    await finalize_lock(ctx, p, top, "auto")
    return N3Outcome("LOCKED", scored, top, gate_info)


async def finalize_lock(ctx: NodeContext, p: InputProfile, top: ScoredCandidate, how: str) -> None:
    if is_correction(p.raw_name, top.canonical_name):
        ctx.edge("EC-3")
        await ctx.emit("DECISION", "ENTITY_AUTO_CORRECTED",
                       f"'{p.raw_name}' corrected to '{top.canonical_name}'; canonical name enforced downstream",
                       payload={"raw_name": p.raw_name, "canonical_name": top.canonical_name, "similarity": p.typo_similarity})
    if how == "auto":
        await ctx.emit("DECISION", "ENTITY_LOCKED",
                       f"Locked {top.canonical_name} ({top.domain or 'no verified domain'}) at {top.s_total:.4f}",
                       metrics={"s_total": top.s_total}, payload=top.model_dump())


def to_json(obj: Any) -> str:
    if hasattr(obj, "model_dump"):
        return json.dumps(obj.model_dump(), default=str)
    if isinstance(obj, list):
        return json.dumps([o.model_dump() if hasattr(o, "model_dump") else o for o in obj], default=str)
    return json.dumps(obj, default=str)


# ============================================================================ shared text helpers
import unicodedata  # noqa: E402
from datetime import datetime, timedelta, timezone  # noqa: E402
from email.utils import parsedate_to_datetime  # noqa: E402

from app.config import (  # noqa: E402
    EMAIL_MAX_WORDS,
    EMAIL_MIN_WORDS,
    GROUNDING_DISCLAIMER,
    HOMEPAGE_MAX_CHARS,
    LINKEDIN_MAX_CHARS,
    MAX_FALLBACK_SUBPAGES,
    STALE_SIGNAL_DAYS,
)
from app.models import utcnow_iso  # noqa: E402
from app.schemas import (  # noqa: E402
    ClaimAuditItem,
    ClaimAuditReportSchema,
    OutputDraft,
    OutreachDraftCandidate,
    OutreachDraftLLM,
    SignalExtractionSchema,
    SourceDocument,
    VerifiedSignal,
)
from app.agent.scoring import r4, rank_signal  # noqa: E402
from app.tools.scraper import fetch_with_fallback, sanitize_text  # noqa: E402

_QUOTES = str.maketrans({"‘": "'", "’": "'", "‚": "'", "‛": "'", "′": "'",
                         "“": '"', "”": '"', "„": '"', "″": '"',
                         "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-", "−": "-",
                         " ": " ", "…": "..."})


def normalize(text: str) -> str:
    """Single normaliser for every substring check (TDR B13)."""
    t = unicodedata.normalize("NFKC", text or "").translate(_QUOTES).casefold()
    return " ".join(t.split())


def quote_in(quote: str, source: str) -> bool:
    q = normalize(quote).strip(" .\"'")
    return bool(q) and q in normalize(source)


def parse_date(value: str | None) -> Optional[datetime]:
    if not value:
        return None
    v = value.strip()
    try:
        d = parsedate_to_datetime(v)
    except (TypeError, ValueError, IndexError):
        d = None
    if d is None:
        try:
            d = datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            m = re.match(r"(\d{4})-(\d{2})-(\d{2})", v)
            if not m:
                return None
            d = datetime(int(m[1]), int(m[2]), int(m[3]))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def iso_date(value: str | None) -> Optional[str]:
    d = parse_date(value)
    return d.date().isoformat() if d else None


_CITE = re.compile(r"\s*\[S\d+\]")


def strip_citations(text: str) -> str:
    t = _CITE.sub("", text)
    t = re.sub(r"\s+([.,;:!?])", r"\1", t)
    return re.sub(r"[ \t]+", " ", t).strip()


def word_count(text: str) -> int:
    return len(re.findall(r"\b[\w'’-]+\b", text))


TEMPORAL_WORDS = re.compile(r"\b(recent|recently|just announced|newly|this week|this month|latest|just launched|just raised)\b", re.I)


def is_relevant(r: SearchResult, canonical: str) -> bool:
    name = normalize(strip_suffixes(canonical))
    blob = normalize(f"{r.title} {r.content} {(r.raw_content or '')[:5000]}")
    return bool(name) and name in blob


_AGGREGATORS = ("crunchbase.com", "zoominfo.com", "linkedin.com", "wikipedia.org", "owler.com", "pitchbook.com",
                "cbinsights.com", "glassdoor.com", "indeed.com", "rocketreach.co", "craft.co", "apollo.io",
                "tracxn.com", "dnb.com", "builtin.com", "wellfound.com", "ycombinator.com", "g2.com", "golden.com")
_AUTH_RANK = {"official": 3, "news": 2, "aggregator": 1}


def source_authority(url: str, domain: Optional[str]) -> str:
    h = _host(url)
    if domain and (h == domain or h.endswith("." + domain)):
        return "official"
    if any(h == a or h.endswith("." + a) for a in _AGGREGATORS):
        return "aggregator"
    return "news"


# ============================================================================ N4
_SUBPAGE_KEYS = ("about", "company", "capabilities", "industries", "product", "products", "solutions", "customers")


def pick_subpages(links: list[str], homepage: str, limit: int = MAX_FALLBACK_SUBPAGES) -> list[str]:
    home = canonicalize_url(homepage)
    scored = []
    for l in links:
        if canonicalize_url(l) == home:
            continue
        segs = [s for s in urlsplit(l).path.lower().split("/") if s]
        if not segs or len(segs) > 2:
            continue
        for rank, key in enumerate(_SUBPAGE_KEYS):
            if any(seg == key or seg.startswith(key + "-") or seg.startswith(key) for seg in segs[:1]):
                scored.append((rank, len(segs), l))
                break
    out = []
    for _, _, l in sorted(scored):
        if l not in out:
            out.append(l)
    return out[:limit]


async def run_node_4(ctx: NodeContext, entity: ScoredCandidate, n2_results: list[SearchResult]) -> list[SourceDocument]:
    name = _q(entity.canonical_name)
    t1q = f'"{name}" (funding OR raised OR series OR acquisition OR launch OR partnership OR leadership OR expansion)'
    t2q = f'"{name}" (careers OR hiring OR "open roles" OR engineering OR operations)'

    async def tier(label, query, **kw):
        try:
            res = await ctx.search.search(query, max_results=6, track=label, **kw)
        except SearchError as e:
            await ctx.emit("TOOL", "SIGNAL_MINING_PASS", f"{label} search failed: {e}", metrics={"tier": label, "hits": 0, "failed": True})
            return []
        rel = [r for r in res if is_relevant(r, entity.canonical_name)]
        await ctx.emit("TOOL", "SIGNAL_MINING_PASS", f"{label}: {len(res)} hits, {len(rel)} mention {entity.canonical_name}",
                       metrics={"tier": label, "hits": len(res), "relevant": len(rel)},
                       payload={"query": query, "relevant_urls": [r.url for r in rel]})
        return rel

    t1, t2 = await asyncio.gather(tier("TIER_1", t1q, topic="news", days=STALE_SIGNAL_DAYS), tier("TIER_2", t2q))

    docs: list[SourceDocument] = []
    seen: set[str] = set()

    def add(url, title, text, published, scraped, origin, hint):
        url = canonicalize_url(url)
        text = sanitize_text(text or "").strip()
        if not text or url in seen:
            return
        seen.add(url)
        docs.append(SourceDocument(source_id=f"D{len(docs) + 1}", url=url, title=title or "", text=text[:6000],
                                   published_at=iso_date(published), scraped_at=scraped, origin=origin, tier_hint=hint))

    for r in t1:
        add(r.url, r.title, r.raw_content or r.content, r.published_at, r.scraped_at, "tavily", "TIER_1_EVENT")
    for r in t2:
        add(r.url, r.title, r.raw_content or r.content, r.published_at, r.scraped_at, "tavily", "TIER_2_HIRING")

    homepage_links: list[str] = []
    all_results = n2_results + t1 + t2
    if entity.domain:
        home = f"https://{entity.domain}"
        fb = next((r for r in all_results if _host(r.url) == entity.domain and (r.raw_content or r.content)), None)

        async def em(level, et, summary, metrics=None, payload=None):
            return await ctx.emit(level, et, f"[Tier 3] {summary}", metrics=metrics, payload=payload)

        out = await fetch_with_fallback(ctx.scraper, home, em, fallback_text=(fb.raw_content or fb.content) if fb else "",
                                        fallback_title=fb.title if fb else "", max_chars=HOMEPAGE_MAX_CHARS)
        homepage_links = out.links
        if out.text:
            add(fb.url if (out.origin == "tavily" and fb) else home, out.title or entity.canonical_name, out.text,
                out.published_at, out.scraped_at, "scrape" if out.origin == "scrape" else "tavily", "TIER_3_POSITIONING")
    else:
        await ctx.emit("TOOL", "SCRAPE_DEGRADED", "[Tier 3] No verified corporate domain; homepage scrape skipped")

    # N2 evidence that already supports the resolved entity (whitelisted URLs from N2)
    sup = set(entity.supporting_urls)
    for r in n2_results:
        if r.url in sup:
            add(r.url, r.title, r.raw_content or r.content, r.published_at, r.scraped_at, "tavily", "TIER_3_POSITIONING")

    if len(t1) + len(t2) < 1:
        ctx.edge("EC-4")
        subs = pick_subpages(homepage_links, f"https://{entity.domain}") if entity.domain else []
        await ctx.emit("DECISION", "SIGNAL_TIER_FALLBACK",
                       f"Tier 1 + Tier 2 yielded 0 relevant results; expanding Tier 3 to {len(subs)} internal page(s)",
                       payload={"subpages": subs})
        for u in subs:
            async def em2(level, et, summary, metrics=None, payload=None, _u=u):
                return await ctx.emit(level, et, f"[Tier 3 fallback] {summary}", metrics=metrics, payload=payload)

            o = await fetch_with_fallback(ctx.scraper, u, em2, max_chars=HOMEPAGE_MAX_CHARS)
            if o.text and o.origin == "scrape":
                add(u, o.title, o.text, o.published_at, o.scraped_at, "scrape", "TIER_3_POSITIONING")

    await ctx.emit("INFO", "SOURCES_COLLECTED", f"{len(docs)} source documents tagged with published_at / scraped_at",
                   metrics={"documents": len(docs)},
                   payload=[{"source_id": d.source_id, "url": d.url, "tier_hint": d.tier_hint, "published_at": d.published_at,
                             "scraped_at": d.scraped_at, "origin": d.origin, "chars": len(d.text)} for d in docs])
    return docs


# ============================================================================ N5
async def run_node_5(ctx: NodeContext, p: InputProfile, entity: ScoredCandidate, docs: list[SourceDocument]) -> dict:
    if not docs:
        raise NodeFailure("NO_GROUNDED_SIGNALS: no source documents were retrieved for the resolved entity")
    blocks, esc_any = [], False
    for d in docs:
        b, esc = prompts.fence(d.source_id, d.text, d.url, {"tier_hint": d.tier_hint, "published_at": d.published_at or "unknown"})
        esc_any |= esc
        blocks.append(b)
    if esc_any:
        await ctx.emit("SECURITY", "INJECTION_FENCE_ESCAPED", "Escaped fence-tag sequences found inside web evidence")
    res = await ctx.llm_call(
        prompts.SIGNAL_SYSTEM,
        f"Target company: {entity.canonical_name} ({entity.domain or 'domain unknown'})\n"
        f"Rep's outreach intent: {p.outreach_intent}\n\nEVIDENCE:\n" + "\n\n".join(blocks),
        SignalExtractionSchema, max_tokens=8000,
    )
    by_url = {d.url: d for d in docs}
    now = datetime.now(timezone.utc)
    kept: list[tuple[VerifiedSignal, Optional[str]]] = []
    discarded = []
    for s in res.parsed.signals:
        url = canonicalize_url(s.source_url)
        doc = by_url.get(url)
        if doc is None:
            discarded.append({"reason": "source_url not in fetched whitelist", "source_url": s.source_url, "quote": s.quote_snippet})
            continue
        if not quote_in(s.quote_snippet, doc.text):
            discarded.append({"reason": "quote_snippet not found verbatim in source text", "source_url": url, "quote": s.quote_snippet})
            continue
        tier, historical = s.tier, False
        pub = parse_date(doc.published_at)
        if pub and now - pub > timedelta(days=STALE_SIGNAL_DAYS):
            historical = True
            if tier == "TIER_1_EVENT":
                tier = "TIER_3_POSITIONING"
                await ctx.emit("DECISION", "TEMPORAL_DOWNGRADE",
                               f"'{s.title}' published {doc.published_at} (> {STALE_SIGNAL_DAYS} d): TIER_1 -> TIER_3, historical",
                               payload={"source_url": url})
        elif pub is None and tier == "TIER_1_EVENT":
            tier = "TIER_3_POSITIONING"  # TDR B9: Tier-1 needs a known publication date
            await ctx.emit("DECISION", "TEMPORAL_DOWNGRADE", f"'{s.title}' has no publication date: TIER_1 -> TIER_3",
                           payload={"source_url": url})
        vs = VerifiedSignal(
            id="", tier=tier, title=s.title, source_url=url, quote_snippet=s.quote_snippet.strip(),
            published_at=doc.published_at, scraped_at=doc.scraped_at, is_historical=historical,
            intent_bridge_score=s.intent_bridge_score, source_authority=source_authority(url, entity.domain),
        )
        vs.rank_score = rank_signal(vs.tier, vs.intent_bridge_score)
        kept.append((vs, s.conflict_group))

    for d in discarded:
        await ctx.emit("VERIFY", "SIGNAL_DISCARDED", f"Provenance guard discarded a signal: {d['reason']}", payload=d)

    # conflict resolution: keep the higher-authority source per conflict group
    groups: dict[str, list[VerifiedSignal]] = {}
    for vs, g in kept:
        if g:
            groups.setdefault(g.strip().lower(), []).append(vs)
    drop: set[int] = set()
    for g, members in groups.items():
        if len(members) < 2:
            continue
        members.sort(key=lambda v: (_AUTH_RANK[v.source_authority], v.rank_score), reverse=True)
        winner = members[0]
        winner.conflict_note = f"Conflicting values for '{g}'; retained {winner.source_authority} source over " + \
            ", ".join(f"{m.source_authority} ({_host(m.source_url)})" for m in members[1:])
        for m in members[1:]:
            drop.add(id(m))
        await ctx.emit("DECISION", "CONFLICT_RESOLVED", winner.conflict_note,
                       payload={"kept": winner.model_dump(), "dropped": [m.model_dump() for m in members[1:]]})
    signals = [vs for vs, _ in kept if id(vs) not in drop]
    signals.sort(key=lambda v: v.rank_score, reverse=True)
    signals = signals[:10]
    for i, v in enumerate(signals, 1):
        v.id = f"S{i}"
    await ctx.emit("LLM", "SIGNALS_EXTRACTED",
                   f"{len(res.parsed.signals)} extracted, {len(discarded)} discarded by provenance guard, {len(signals)} verified",
                   metrics={"extracted": len(res.parsed.signals), "discarded": len(discarded), "verified": len(signals), "tokens": res.total_tokens},
                   payload=[v.model_dump() for v in signals])
    if not signals:
        raise NodeFailure("NO_GROUNDED_SIGNALS: every extracted signal failed provenance verification")
    primary = signals[0].id
    secondary = signals[1].id if len(signals) > 1 else None
    await ctx.emit("DECISION", "HOOK_SELECTED",
                   f"Primary hook {primary}: {signals[0].title} (rank {signals[0].rank_score:.4f})"
                   + (f"; secondary {secondary}: {signals[1].title}" if secondary else ""),
                   metrics={"primary_rank": signals[0].rank_score, "formula": "0.40*tier_weight + 0.60*intent_bridge_score"},
                   payload={"primary_hook_id": primary, "secondary_hook_id": secondary})
    return {"signals": [v.model_dump() for v in signals], "primary_hook_id": primary, "secondary_hook_id": secondary}


# ============================================================================ N6
def _signal_blocks(signals: list[VerifiedSignal]) -> str:
    out = []
    for s in signals:
        temporal = "historical" if s.is_historical else ("undated" if not s.published_at else "current")
        b, _ = prompts.fence(s.id, s.quote_snippet, s.source_url,
                             {"tier": s.tier, "published_at": s.published_at or "unknown", "temporal_status": temporal})
        out.append(b)
    return "\n\n".join(out)


def check_draft(d: OutreachDraftCandidate, p: InputProfile, entity: ScoredCandidate, allowed_ids: set[str], no_temporal: bool) -> list[str]:
    issues = []
    wc = word_count(d.email_body_clean)
    if not EMAIL_MIN_WORDS <= wc <= EMAIL_MAX_WORDS:
        issues.append(f"email body is {wc} words; must be {EMAIL_MIN_WORDS}-{EMAIL_MAX_WORDS}")
    if len(d.linkedin_note) >= LINKEDIN_MAX_CHARS:
        issues.append(f"linkedin_note is {len(d.linkedin_note)} chars; must be < {LINKEDIN_MAX_CHARS}")
    used = set(re.findall(r"\[(S\d+)\]", d.email_body_cited))
    if not used:
        issues.append("email body has no [S#] citations")
    if used - allowed_ids:
        issues.append(f"cites unknown signals {sorted(used - allowed_ids)}; allowed {sorted(allowed_ids)}")
    if is_correction(p.raw_name, entity.canonical_name):
        blob = " ".join([d.subject_a, d.subject_b, d.email_body_cited, d.linkedin_note])
        if re.search(rf"\b{re.escape(p.raw_name)}\b", blob, re.I):
            issues.append(f"uses the misspelled name '{p.raw_name}' instead of '{entity.canonical_name}'")
    if no_temporal:
        blob = " ".join([d.subject_a, d.subject_b, d.email_body_clean, d.linkedin_note])
        m = TEMPORAL_WORDS.search(blob)
        if m:
            issues.append(f"uses temporal word '{m.group(0)}' with a historical/undated signal")
    return issues


async def run_node_6(ctx: NodeContext, p: InputProfile, entity: ScoredCandidate, signals: list[VerifiedSignal],
                     primary_id: str, secondary_id: Optional[str], remediation: list[dict] | None = None,
                     previous: OutreachDraftCandidate | None = None) -> OutreachDraftCandidate:
    chosen = [s for s in signals if s.id in {primary_id, secondary_id}]
    allowed = {s.id for s in chosen}
    no_temporal = any(s.is_historical or not s.published_at for s in chosen)
    brief = (
        f"Canonical company name (use exactly): {entity.canonical_name}\n"
        f"Company domain: {entity.domain or 'unknown'}; industry: {entity.industry}; HQ: {entity.hq_location}\n"
        f"Sender's outreach intent / value proposition: {p.outreach_intent}\n"
        f"Primary hook: {primary_id}" + (f"; secondary hook: {secondary_id}" if secondary_id else "") + "\n"
        f"Allowed citation tags: {', '.join(sorted(allowed))}\n"
        + ("Temporal words are FORBIDDEN (a signal is historical or undated).\n" if no_temporal else "")
        + "\nVERIFIED SIGNALS:\n" + _signal_blocks(chosen)
    )
    if remediation:
        fixes = "\n".join(f"- {r['claim_id']} [{r['action']}] \"{r['claim_text']}\": {r['instruction']}" for r in remediation)
        brief += (f"\n\nREMEDIATION REQUIRED. Your previous draft was:\n{previous.email_body_cited if previous else ''}\n\n"
                  f"Apply exactly these audit instructions (REWRITE -> restate using only the quoted words; REMOVE -> delete the claim):\n{fixes}\n"
                  "Keep everything else that was supported.")
    issues: list[str] = []
    draft: OutreachDraftCandidate | None = None
    for attempt in range(2):  # TDR D4: one regeneration on constraint violations
        prompt = brief if attempt == 0 else brief + "\n\nFix these constraint violations in your previous attempt:\n- " + "\n- ".join(issues)
        res = await ctx.llm_call(prompts.DRAFT_SYSTEM, prompt, OutreachDraftLLM, max_tokens=4000)
        llm_d: OutreachDraftLLM = res.parsed
        draft = OutreachDraftCandidate(**llm_d.model_dump(), email_body_clean=strip_citations(llm_d.email_body_cited))
        issues = check_draft(draft, p, entity, allowed, no_temporal)
        if not issues:
            break
    draft.constraint_warnings = issues
    await ctx.emit(
        "LLM", "DRAFT_SYNTHESIZED",
        f"Draft {'re' if remediation else ''}synthesized: {word_count(draft.email_body_clean)} words, LinkedIn {len(draft.linkedin_note)} chars"
        + (f"; {len(issues)} constraint warning(s)" if issues else ""),
        metrics={"words": word_count(draft.email_body_clean), "linkedin_chars": len(draft.linkedin_note),
                 "remediation_pass": bool(remediation), "warnings": issues},
        payload=draft.model_dump(),
    )
    return draft


# ============================================================================ N7
@dataclass
class N7Result:
    output: Optional[OutputDraft] = None
    remediation: Optional[list[dict]] = None


_STATUS_ACTION = {"SUPPORTED": "KEEP", "PARTIALLY_SUPPORTED": "REWRITE", "UNSUPPORTED": "REMOVE"}


def verify_claims(claims: list[ClaimAuditItem], signals: list[VerifiedSignal]) -> list[tuple[ClaimAuditItem, Optional[str]]]:
    """Programmatic substring verification (SRS N7.3) + action/status consistency."""
    by_id = {s.id: s for s in signals}
    out = []
    for c in claims:
        note = None
        if c.verification_status == "SUPPORTED":
            sig = by_id.get(c.source_id or "")
            if sig is None:
                note = f"source_id {c.source_id!r} is not a verified signal"
            elif not c.supporting_quote or not quote_in(c.supporting_quote, sig.quote_snippet):
                note = "supporting_quote is not a substring of the signal's quote_snippet"
            if note:
                c = c.model_copy(update={"verification_status": "UNSUPPORTED", "action": "REMOVE",
                                         "rationale": f"{c.rationale} [Programmatic downgrade: {note}]"})
        c = c.model_copy(update={"action": _STATUS_ACTION[c.verification_status]})
        out.append((c, note))
    return out


def split_sentences(text: str) -> list[str]:
    # split after terminal punctuation or after a trailing [S#] tag, never inside a tag
    parts = re.split(r"(?:(?<=[.!?])|(?<=[.!?]\]))\s+(?=[A-Z\"'(])|(?<=\])\s+(?=[A-Z])|\n+", text)
    return [s for s in (x.strip() for x in parts) if s]


def _sentence_for(claim: str, sentences: list[str]) -> Optional[int]:
    cn = normalize(strip_citations(claim))
    best, best_i = 0.0, None
    for i, s in enumerate(sentences):
        sn = normalize(strip_citations(s))
        if cn and cn in sn:
            return i
        a, b = set(cn.split()), set(sn.split())
        ov = len(a & b) / max(1, len(a))
        if ov > best:
            best, best_i = ov, i
    return best_i if best >= 0.6 else None


async def run_node_7(ctx: NodeContext, p: InputProfile, entity: ScoredCandidate, signals: list[VerifiedSignal],
                     draft: OutreachDraftCandidate, primary_id: str, secondary_id: Optional[str], can_remediate: bool) -> N7Result:
    chosen = [s for s in signals if s.id in {primary_id, secondary_id}]
    res = await ctx.llm_call(
        prompts.AUDIT_SYSTEM,
        f"Target company: {entity.canonical_name}\nSender's own pitch (not a claim about the target): {p.outreach_intent}\n\n"
        f"VERIFIED SIGNALS:\n{_signal_blocks(chosen)}\n\nEMAIL TO AUDIT (cited version):\n{draft.email_body_cited}",
        ClaimAuditReportSchema, max_tokens=6000,
    )
    checked = verify_claims(res.parsed.claims, chosen)
    for c, note in checked:
        if note:
            await ctx.emit("VERIFY", "CLAIM_DOWNGRADED", f"{c.claim_id} downgraded to UNSUPPORTED: {note}", payload=c.model_dump())
    claims = [c for c, _ in checked]
    bad = [c for c in claims if c.action in ("REWRITE", "REMOVE")]

    if bad and can_remediate:
        by_id = {s.id: s for s in chosen}
        instr = [{
            "claim_id": c.claim_id, "claim_text": c.claim_text, "action": c.action,
            "instruction": (f"Rewrite strictly using the quote: \"{by_id[c.source_id].quote_snippet}\"" if c.action == "REWRITE" and c.source_id in by_id
                            else "Remove this claim entirely." if c.action == "REMOVE" else c.rationale),
        } for c in bad]
        await ctx.emit("VERIFY", "CLAIM_REMEDIATION_TRIGGERED",
                       f"{len(bad)} claim(s) need remediation ({', '.join(f'{c.claim_id}:{c.action}' for c in bad)}); re-running N6 once",
                       metrics={"rewrite": sum(c.action == "REWRITE" for c in bad), "remove": sum(c.action == "REMOVE" for c in bad)},
                       payload={"instructions": instr, "claims": [c.model_dump() for c in claims]})
        return N7Result(remediation=instr)

    warnings = list(draft.constraint_warnings)
    pruned: list[str] = []
    if bad:  # retry budget exhausted -> deterministic sentence pruning (TDR A11)
        sentences = split_sentences(draft.email_body_cited)
        drop_idx = set()
        for c in bad:
            i = _sentence_for(c.claim_text, sentences)
            if i is not None:
                drop_idx.add(i)
            pruned.append(c.claim_id)
        kept_sents = [s for i, s in enumerate(sentences) if i not in drop_idx]
        new_cited = " ".join(kept_sents)
        draft = draft.model_copy(update={"email_body_cited": new_cited, "email_body_clean": strip_citations(new_cited)})
        await ctx.emit("VERIFY", "CLAIM_SENTENCE_PRUNED",
                       f"Remediation budget exhausted; pruned {len(drop_idx)} sentence(s) carrying {', '.join(pruned)}",
                       payload={"pruned_claim_ids": pruned, "dropped_sentences": [sentences[i] for i in sorted(drop_idx)]})
        wc = word_count(draft.email_body_clean)
        if wc < EMAIL_MIN_WORDS:
            warnings.append(f"WORD_COUNT_BELOW_MIN: {wc} words after pruning")
            await ctx.emit("VERIFY", "WORD_COUNT_BELOW_MIN", f"Email body is {wc} words after pruning (< {EMAIL_MIN_WORDS})")

    remaining = [c for c in claims if c.claim_id not in pruned]
    supported = sum(c.verification_status == "SUPPORTED" for c in remaining)
    score = r4(supported / max(1, len(remaining)))
    if not remaining:
        warnings.append("NO_AUDITABLE_CLAIMS: the auditor found no factual claims about the company")
    output = OutputDraft(draft=draft, claims=claims, evidence_alignment_score=score, grounding_disclaimer=GROUNDING_DISCLAIMER,
                         primary_hook_id=primary_id, secondary_hook_id=secondary_id, pruned_claim_ids=pruned, warnings=warnings)
    await ctx.emit("VERIFY", "PROVENANCE_AUDITED",
                   f"Evidence alignment {score:.2f}: {supported}/{len(remaining)} claims supported" + (f"; pruned {pruned}" if pruned else ""),
                   metrics={"evidence_alignment_score": score, "supported": supported, "total": len(remaining), "pruned": len(pruned)},
                   payload={"claims": [c.model_dump() for c in claims], "grounding_disclaimer": GROUNDING_DISCLAIMER})
    await ctx.emit("INFO", "RUN_COMPLETED", f"Outreach draft ready for human review ({entity.canonical_name})",
                   metrics={"evidence_alignment_score": score})
    return N7Result(output=output)
