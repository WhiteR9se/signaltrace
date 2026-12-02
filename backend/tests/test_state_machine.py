import pytest
"""State machine: startup reconciliation (Phase 1) + routing/HITL/resume (Phase 3+)."""
import json

from sqlalchemy import select

from app import database
from app.config import RECOVERY_ERROR_REASON
from app.models import Run, TelemetryEvent
from tests.conftest import make_run


async def test_orphaned_runs_become_interrupted_on_startup(db, monkeypatch, emitter):
    import app.main as main_mod

    monkeypatch.setattr(main_mod, "get_emitter", lambda: emitter)
    running = await make_run("RUNNING", last_completed_node="N2")
    queued = await make_run("QUEUED")
    done = await make_run("COMPLETED")
    paused = await make_run("AWAITING_DISAMBIGUATION", last_completed_node="N3")

    ids = await main_mod.reconcile_orphaned_runs()
    assert set(ids) == {running, queued}

    async with database.session() as s:
        rows = {r.id: r for r in (await s.scalars(select(Run))).all()}
        assert rows[running].status == "INTERRUPTED"
        assert rows[running].error_reason == RECOVERY_ERROR_REASON
        assert rows[running].last_completed_node == "N2"  # checkpoint preserved
        assert rows[queued].status == "INTERRUPTED"
        assert rows[done].status == "COMPLETED"
        assert rows[paused].status == "AWAITING_DISAMBIGUATION"  # HITL pause is not an orphan
        evs = (await s.scalars(select(TelemetryEvent).where(TelemetryEvent.run_id == running))).all()
        assert [e.event_type for e in evs] == ["SYSTEM_RECOVERY_RECONCILED"]
        assert evs[0].node == "SYSTEM"


async def test_lifespan_runs_reconciliation(tmp_path, monkeypatch):
    """Full process restart path: real lifespan hook against a pre-existing DB file."""
    from fastapi.testclient import TestClient

    from app.config import get_settings

    url = f"sqlite+aiosqlite:///{tmp_path}/restart.db"
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    database.init_engine(url)
    await database.create_all()
    rid = await make_run("RUNNING", last_completed_node="N5")
    await database.dispose()

    import app.main as main_mod
    import app.telemetry as tel

    tel.emitter = None
    with TestClient(main_mod.create_app()) as c:
        assert c.get("/health").status_code == 200
    database.init_engine(url)
    async with database.session() as s:
        r = await s.get(Run, rid)
        assert r.status == "INTERRUPTED" and r.last_completed_node == "N5"
    await database.dispose()
    get_settings.cache_clear()


async def test_sequence_numbers_unique_and_monotonic(db, emitter):
    import asyncio

    rid = await make_run("RUNNING")
    await asyncio.gather(*[emitter.emit(rid, "N1", "INFO", "X", f"e{i}") for i in range(25)])
    async with database.session() as s:
        seqs = sorted((await s.scalars(select(TelemetryEvent.sequence_num).where(TelemetryEvent.run_id == rid))).all())
    assert seqs == list(range(1, 26))


async def test_unique_constraint_blocks_duplicate_sequence(db):
    import pytest
    from sqlalchemy.exc import IntegrityError

    rid = await make_run("RUNNING")
    async with database.session() as s:
        s.add(TelemetryEvent(run_id=rid, sequence_num=1, elapsed_ms=0, node="N1", level="INFO", event_type="A", summary="a"))
        await s.commit()
        s.add(TelemetryEvent(run_id=rid, sequence_num=1, elapsed_ms=0, node="N1", level="INFO", event_type="B", summary="b"))
        with pytest.raises(IntegrityError):
            await s.commit()


async def test_wal_mode_enabled(db):
    from sqlalchemy import text

    if not database.is_sqlite(db):
        pytest.skip("SQLite-only (WAL pragma)")

    async with database.session() as s:
        mode = (await s.execute(text("PRAGMA journal_mode"))).scalar()
        fk = (await s.execute(text("PRAGMA foreign_keys"))).scalar()
    assert mode.lower() == "wal" and fk == 1


# ------------------------------------------------------------------ Phase 3: N1-N3 routing
from app.agent.orchestrator import Orchestrator, Services  # noqa: E402
from app.schemas import CandidateExtractionSchema, TypoCheckSchema  # noqa: E402
from tests.fakes import FakeLLM, FakeSearch, cand, sr  # noqa: E402

NO_TYPO = TypoCheckSchema(suspected_typo=False, canonical_candidate=None, reasoning="fine")


async def _run_to_n3(emitter, llm, search, **inputs):
    orch = Orchestrator(Services(llm, search, None), emitter=emitter, stop_after="N3")
    rid = await make_run("QUEUED", **inputs)
    orch.submit(rid)
    await orch.wait(rid)
    async with database.session() as s:
        run = await s.get(Run, rid)
        evs = (await s.scalars(select(TelemetryEvent).where(TelemetryEvent.run_id == rid).order_by(TelemetryEvent.sequence_num))).all()
    return run, [e.event_type for e in evs], evs, orch


async def test_ec1_homonym_collision_pauses_for_hitl(db, emitter):
    urls = ["https://googlesystems.in/about", "https://about.google/company"]
    search = FakeSearch(default=[sr(urls[0], "Google Systems Pune", "IT networking in Pune"), sr(urls[1], "Google LLC", "Search giant")])
    llm = FakeLLM({"TypoCheckSchema": NO_TYPO, "CandidateExtractionSchema": CandidateExtractionSchema(candidates=[
        cand("Google Systems Pvt Ltd", "googlesystems.in", [urls[0]], 1.0, 0.5, 0.2, auth=0.3),  # 0.3+0.225+0.05=0.575
        cand("Google LLC", "google.com", [urls[1]], 0.5, 0.2, 0.9, auth=0.99),               # 0.15+0.09+0.225=0.465
    ])})
    run, types, _, _ = await _run_to_n3(emitter, llm, search, company_name="Google Systems",
                                        description="IT networking vendor in Pune, India", intent="Offering B2B managed cloud backup partnerships")
    assert run.status == "AWAITING_DISAMBIGUATION" and run.last_completed_node == "N3"
    assert "DISAMBIGUATION_REQUIRED" in types and "ENTITY_LOCKED" not in types
    assert json.loads(run.detected_edge_cases_json) == ["EC-1"]
    gate = json.loads(run.candidate_entities_json)["gate"]
    assert gate["margin"] == 0.11 and run.resolved_entity_json is None
    # Track B negative-filtered query for <= 2 token stems
    assert any(t == "B" and "-wikipedia" in q for t, q, *_ in search.queries)


async def test_ec1_large_margin_auto_locks_and_rejects_homonym(db, emitter):
    urls = ["https://googlesystems.in/about", "https://about.google/company"]
    search = FakeSearch(default=[sr(urls[0]), sr(urls[1])])
    llm = FakeLLM({"TypoCheckSchema": NO_TYPO, "CandidateExtractionSchema": CandidateExtractionSchema(candidates=[
        cand("Google LLC", "google.com", [urls[1]], 0.5, 0.0, 0.3),
        cand("Google Systems", "googlesystems.in", [urls[0]], 1.0, 0.95, 0.9),
    ])})
    run, types, evs, _ = await _run_to_n3(emitter, llm, search, company_name="Google Systems",
                                          description="IT networking vendor in Pune, India", intent="Offering managed backup")
    assert run.status == "RUNNING" and run.last_completed_node == "N3"  # would continue to N4
    assert types.count("HOMONYM_REJECTED") == 1 and "ENTITY_LOCKED" in types
    assert json.loads(run.resolved_entity_json)["canonical_name"] == "Google Systems"
    rej = next(e for e in evs if e.event_type == "HOMONYM_REJECTED")
    assert "Google LLC" in rej.summary


async def test_ec2_sparse_mode_switches_weights_and_skips_typo_llm(db, emitter):
    u = ["https://linear.app", "https://www.analog.com/linear"]
    search = FakeSearch(default=[sr(u[0], "Linear"), sr(u[1], "Linear Technology")])
    llm = FakeLLM({"CandidateExtractionSchema": CandidateExtractionSchema(candidates=[
        cand("Linear", "linear.app", [u[0]], 1.0, 0.7, 0.95),           # sparse+empty: 0.30 + 0 + 0.5225 = 0.8225
        cand("Linear Technology", "analog.com", [u[1]], 1.0, 0.7, 0.2),  # 0.30 + 0 + 0.11 = 0.41
    ])})
    run, types, _, _ = await _run_to_n3(emitter, llm, search, company_name="Linear", description="", intent="Selling DevTools analytics")
    assert llm.count("TypoCheckSchema") == 0
    assert "SPARSE_DISCOVERY_MODE" in types and "EC-2" in json.loads(run.detected_edge_cases_json)
    c = json.loads(run.candidate_entities_json)["candidates"]
    assert c[0]["canonical_name"] == "Linear" and c[0]["s_total"] == 0.8225 and c[0]["description_alignment_score"] == 0.0
    assert json.loads(run.resolved_entity_json)["domain"] == "linear.app"


async def test_ec3_typo_detected_searched_both_and_auto_corrected(db, emitter):
    u = "https://www.snowflake.com/company"
    search = FakeSearch(default=[sr(u, "Snowflake", "Cloud data platform")])
    llm = FakeLLM({
        "TypoCheckSchema": TypoCheckSchema(suspected_typo=True, canonical_candidate="Snowflake", reasoning="transposed n/o"),
        "CandidateExtractionSchema": CandidateExtractionSchema(candidates=[cand("Snowflake", "snowflake.com", [u], 0.85, 0.95, 0.9)]),
    })
    run, types, _, _ = await _run_to_n3(emitter, llm, search, company_name="Sonwflake",
                                        description="Cloud data platform", intent="Selling GPU observability")
    prof = json.loads(run.input_profile_json)
    assert prof["suspected_typo"] and prof["typo_similarity"] == 0.8889
    assert [t for t, *_ in search.queries] == ["A", "B", "C"]
    assert '"Sonwflake"' in search.queries[0][1] and '"Snowflake"' in search.queries[1][1] and '"Snowflake"' in search.queries[2][1]
    assert "ENTITY_AUTO_CORRECTED" in types and "EC-3" in json.loads(run.detected_edge_cases_json)


async def test_typo_rejected_when_similarity_below_threshold(db, emitter):
    search = FakeSearch(default=[sr("https://x.com")])
    llm = FakeLLM({"TypoCheckSchema": TypoCheckSchema(suspected_typo=True, canonical_candidate="Microsoft", reasoning="?"),
                   "CandidateExtractionSchema": CandidateExtractionSchema(candidates=[])})
    run, _, _, _ = await _run_to_n3(emitter, llm, search, company_name="Apex Castings", description="Foundry in Ohio making parts")
    assert json.loads(run.input_profile_json)["suspected_typo"] is False


async def test_ec5_fabricated_entity_trips_circuit_breaker(db, emitter):
    search = FakeSearch(default=[sr("https://xylophone.music/wiki", "Xylophone", "a musical instrument")])
    llm = FakeLLM({"CandidateExtractionSchema": CandidateExtractionSchema(candidates=[
        # LLM invents a company with a URL that was never retrieved -> discarded by fabrication guard
        cand("Xylophone Quantum Banana 999 Inc", "xqb999.ai", ["https://xqb999.ai"], 1.0, 0.0, 0.9),
    ])})
    run, types, _, _ = await _run_to_n3(emitter, llm, search, company_name="Xylophone Quantum Banana 999", description="", intent="Selling CRM software")
    assert run.status == "UNVERIFIABLE_ENTITY"
    assert "CANDIDATE_DISCARDED" in types and types[-1] == "CIRCUIT_BREAKER_TRIGGERED"
    assert "EC-5" in json.loads(run.detected_edge_cases_json) and run.resolved_entity_json is None


async def test_ec5_low_score_trips_breaker(db, emitter):
    u = "https://xylo.example.com"
    search = FakeSearch(default=[sr(u)])
    llm = FakeLLM({"CandidateExtractionSchema": CandidateExtractionSchema(candidates=[cand("Xylo Ltd", None, [u], 0.3, 0.0, 0.3)])})
    run, types, _, _ = await _run_to_n3(emitter, llm, search, company_name="Xylophone Quantum Banana 999", description="", intent="Selling CRM software")
    assert run.status == "UNVERIFIABLE_ENTITY" and "CIRCUIT_BREAKER_TRIGGERED" in types


async def test_all_search_tracks_failing_is_failed_not_unverifiable(db, emitter):
    llm = FakeLLM({"TypoCheckSchema": NO_TYPO})
    run, types, _, _ = await _run_to_n3(emitter, llm, FakeSearch(fail_tracks={"*"}), company_name="Stripe")
    assert run.status == "FAILED" and "All entity-discovery search tracks failed" in run.error_reason
    assert types.count("SEARCH_FAILED") == 3 and types[-1] == "RUN_FAILED" and run.last_completed_node == "N1"


async def test_unverified_domain_is_dropped(db, emitter):
    u = "https://news.example.com/acme"
    search = FakeSearch(default=[sr(u)])
    llm = FakeLLM({"TypoCheckSchema": NO_TYPO, "CandidateExtractionSchema": CandidateExtractionSchema(candidates=[
        cand("Acme", "169.254.169.254", [u], 1, 1, 1), ])})
    run, types, _, _ = await _run_to_n3(emitter, llm, search, company_name="Acme", description="Industrial foundry in Ohio")
    assert json.loads(run.resolved_entity_json)["domain"] is None


async def test_checkpoint_persisted_after_each_node(db, emitter):
    u = "https://stripe.com"
    llm = FakeLLM({"TypoCheckSchema": NO_TYPO, "CandidateExtractionSchema": CandidateExtractionSchema(candidates=[cand("Stripe", "stripe.com", [u], 1, 1, 1)])})
    run, _, _, _ = await _run_to_n3(emitter, llm, FakeSearch(default=[sr(u)]))
    assert run.input_profile_json and run.raw_search_results_json and run.candidate_entities_json and run.resolved_entity_json
    assert run.total_tokens == 240  # 2 LLM calls x 120


# ------------------------------------------------------------------ Phase 4: N4-N7
from tests.pipeline import (  # noqa: E402
    HIRING_QUOTE, HIRING_URL, NEWS_QUOTE, NEWS_URL, claim, default_search, draft, email, llm_script, run_pipeline, scraper,
)
from app.schemas import ClaimAuditReportSchema as _CAR, ExtractedSignal, SignalExtractionSchema  # noqa: E402

GOOD = "Acme is currently hiring five backend engineers [S1]."
GOOD_AUDIT = _CAR(claims=[claim("C1", "Acme is currently hiring five backend engineers", "S1", "hiring five backend engineers", "SUPPORTED")])


async def test_happy_path_end_to_end_with_fakes(db, emitter):
    llm = FakeLLM(llm_script(drafts=[draft(email(GOOD))], audits=[GOOD_AUDIT]))
    run, types, _, _, t = await run_pipeline(emitter, llm)
    assert run.status == "COMPLETED" and run.last_completed_node == "N7"
    for et in ("INPUT_PROFILED", "SEARCH_EXECUTED", "URLS_DEDUPLICATED", "CANDIDATES_SCORED", "ENTITY_LOCKED",
               "SIGNAL_MINING_PASS", "SCRAPE_COMPLETED", "SIGNALS_EXTRACTED", "HOOK_SELECTED", "DRAFT_SYNTHESIZED",
               "PROVENANCE_AUDITED", "RUN_COMPLETED"):
        assert et in types, et
    assert "SIGNAL_TIER_FALLBACK" not in types
    vs = json.loads(run.verified_signals_json)
    assert vs["primary_hook_id"] == "S1" and vs["signals"][0]["source_url"] == HIRING_URL  # rank 0.4*0.7+0.6*0.9=0.82 > 0.70
    assert vs["signals"][1]["tier"] == "TIER_1_EVENT"
    out = json.loads(run.output_draft_json)
    assert out["evidence_alignment_score"] == 1.0 and out["grounding_disclaimer"]
    whitelist = {s["source_url"] for s in vs["signals"]}
    assert whitelist <= {r["url"] for r in json.loads(run.raw_search_results_json)} | {d["url"] for d in json.loads(run.raw_signals_json)}
    docs = json.loads(run.raw_signals_json)
    news = next(d for d in docs if d["url"] == NEWS_URL)
    assert news["published_at"] == "2026-11-02" and news["scraped_at"]


async def test_ec4_low_signal_fallback_scrapes_internal_pages(db, emitter):
    from app.schemas import SearchResult as SR

    off_topic = [SR(url="https://news.example.org/other", title="Other co", content="unrelated foundry", scraped_at="t")]
    about = "<html><body><article><p>" + "Acme Precision Castings pours aluminium and bronze parts for aerospace OEMs. " * 5 + "</p></article></body></html>"
    caps = "<html><body><article><p>" + "Capabilities: sand casting, investment casting and CNC finishing up to 2 tonnes. " * 5 + "</p></article></body></html>"
    s, t = scraper({"/": __import__("tests.pipeline", fromlist=["HOME_HTML"]).HOME_HTML, "/about": about, "/capabilities": caps})
    sig = SignalExtractionSchema(signals=[ExtractedSignal(tier="TIER_3_POSITIONING", title="Casting capabilities",
                                                          source_url="https://acme.com/capabilities",
                                                          quote_snippet="Capabilities: sand casting, investment casting and CNC finishing up to 2 tonnes.",
                                                          intent_bridge_score=0.8)])
    audit = _CAR(claims=[claim("C1", "Acme offers sand casting", "S1", "sand casting, investment casting", "SUPPORTED")])
    llm = FakeLLM(llm_script(drafts=[draft(email("Acme offers sand casting, investment casting and CNC finishing [S1]."))], audits=[audit], signals=sig))
    run, types, _, _, _ = await run_pipeline(emitter, llm, search=default_search(t1=off_topic, t2=[]), scraper_t=(s, t))
    assert run.status == "COMPLETED", run.error_reason
    assert "SIGNAL_TIER_FALLBACK" in types and "EC-4" in json.loads(run.detected_edge_cases_json)
    paths = [r.url.path for r in t.requests]
    assert "/about" in paths and "/capabilities" in paths and "/blog/post-1" not in paths
    assert {r.headers["host"] for r in t.requests} == {"acme.com"}


async def test_n5_guards_whitelist_substring_staleness_and_conflicts(db, emitter):
    t1 = [sr(NEWS_URL, "Old raise", NEWS_QUOTE, published_at="2025-01-10")]
    sig = SignalExtractionSchema(signals=[
        ExtractedSignal(tier="TIER_1_EVENT", title="Old raise", source_url=NEWS_URL + "?utm_source=x", quote_snippet=NEWS_QUOTE, intent_bridge_score=0.6),
        ExtractedSignal(tier="TIER_2_HIRING", title="Paraphrase", source_url=HIRING_URL, quote_snippet="Acme hires many engineers.", intent_bridge_score=0.9),
        ExtractedSignal(tier="TIER_3_POSITIONING", title="Invented", source_url="https://evil.example/fake", quote_snippet="x", intent_bridge_score=1),
        ExtractedSignal(tier="TIER_3_POSITIONING", title="HQ news", source_url=HIRING_URL, quote_snippet="Acme careers page.", intent_bridge_score=0.3, conflict_group="hq"),
        ExtractedSignal(tier="TIER_3_POSITIONING", title="HQ official", source_url="https://acme.com", quote_snippet="Acme Corp builds payment infrastructure for online businesses worldwide.", intent_bridge_score=0.3, conflict_group="HQ"),
    ])
    audit = _CAR(claims=[claim("C1", "Acme builds payment infrastructure", "S1", "builds payment infrastructure", "SUPPORTED")])
    llm = FakeLLM(llm_script(drafts=[draft(email("Acme builds payment infrastructure for online businesses [S1]."))], audits=[audit], signals=sig))
    run, types, evs, _, _ = await run_pipeline(emitter, llm, search=default_search(t1=t1))
    assert run.status == "COMPLETED", run.error_reason
    assert types.count("SIGNAL_DISCARDED") == 2 and "TEMPORAL_DOWNGRADE" in types and "CONFLICT_RESOLVED" in types
    vs = {s["title"]: s for s in json.loads(run.verified_signals_json)["signals"]}
    assert set(vs) == {"Old raise", "HQ official"}
    assert vs["Old raise"]["tier"] == "TIER_3_POSITIONING" and vs["Old raise"]["is_historical"] is True
    assert vs["HQ official"]["source_authority"] == "official" and vs["HQ official"]["conflict_note"]


async def test_no_grounded_signals_fails_run(db, emitter):
    sig = SignalExtractionSchema(signals=[ExtractedSignal(tier="TIER_3_POSITIONING", title="x", source_url="https://nowhere.example", quote_snippet="x", intent_bridge_score=1)])
    llm = FakeLLM(llm_script(drafts=[draft(email(GOOD))], audits=[GOOD_AUDIT], signals=sig))
    run, types, _, _, _ = await run_pipeline(emitter, llm)
    assert run.status == "FAILED" and "NO_GROUNDED_SIGNALS" in run.error_reason and run.last_completed_node == "N4"
    assert run.output_draft_json is None


async def test_historical_signal_forbids_temporal_words(db, emitter):
    t1 = [sr(NEWS_URL, "Old raise", NEWS_QUOTE, published_at="2024-03-01")]
    sig = SignalExtractionSchema(signals=[ExtractedSignal(tier="TIER_1_EVENT", title="Old raise", source_url=NEWS_URL, quote_snippet=NEWS_QUOTE, intent_bridge_score=0.9)])
    bad = draft(email("Congrats on the recent Series B: Acme raised a $40 million Series B [S1]."))
    fixed = draft(email("Acme raised a $40 million Series B led by Example Ventures [S1]."))
    audit = _CAR(claims=[claim("C1", "Acme raised a $40 million Series B", "S1", "raised a $40 million Series B", "SUPPORTED")])
    llm = FakeLLM(llm_script(drafts=[bad, fixed], audits=[audit], signals=sig))
    run, types, evs, _, _ = await run_pipeline(emitter, llm, search=default_search(t1=t1, t2=[]))
    assert run.status == "COMPLETED"
    assert llm.count("OutreachDraftLLM") == 2  # one regeneration for the temporal-word violation
    regen_prompt = [u for n, _, u in llm.calls if n == "OutreachDraftLLM"][1]
    assert "temporal word 'recent'" in regen_prompt
    assert "recent" not in json.loads(run.output_draft_json)["draft"]["email_body_clean"].lower()


# ------------------------------------------------------------------ Phase 5: HITL + recovery through the API
from tests.conftest import wait_status  # noqa: E402


async def test_hitl_resolve_resumes_at_n4_without_rerunning_n1_n3(api, monkeypatch):
    llm, search = api.orch.services.llm, api.orch.services.search
    calls, queries = [], []
    orig_llm, orig_search = llm.generate_structured, search.search

    async def spy_llm(s, u, schema, max_tokens=8000):
        calls.append(schema.__name__)
        return await orig_llm(s, u, schema, max_tokens)

    async def spy_search(q, **kw):
        queries.append(kw.get("track"))
        return await orig_search(q, **kw)

    monkeypatch.setattr(llm, "generate_structured", spy_llm)
    monkeypatch.setattr(search, "search", spy_search)
    rid = (await api.post("/api/runs", json={"company_name": "Google Systems", "description": "IT networking vendor in Pune, India",
                                            "outreach_intent": "Offering B2B managed cloud backup partnerships"})).json()["run_id"]
    paused = await wait_status(api, rid, {"AWAITING_DISAMBIGUATION"})
    assert [c["candidate_id"] for c in paused["candidates"]] == ["E1", "E2"] and paused["gate"]["margin"] < 0.22
    before_calls, before_q = list(calls), list(queries)
    calls.clear(), queries.clear()
    r = await api.post(f"/api/runs/{rid}/resolve", json={"candidate_id": "E1"})
    assert r.status_code == 202 and r.json()["resume_at"] == "N4"
    done = await wait_status(api, rid, {"COMPLETED", "FAILED"})
    assert done["status"] == "COMPLETED", done["error_reason"]
    assert "TypoCheckSchema" not in calls and "CandidateExtractionSchema" not in calls
    assert set(queries) == {"TIER_1", "TIER_2"} and {"A", "B", "C"} <= set(before_q)
    types = [e["event_type"] for e in done["events"]]
    assert types.count("INPUT_PROFILED") == 1 and types.count("CANDIDATES_SCORED") == 1
    i = types.index("HUMAN_DISAMBIGUATION_CONFIRMED")
    assert "HOMONYM_REJECTED" in types[i:] and types.index("NODE_RESUMED") > i
    assert done["selected_candidate_id"] == "E1" and "EC-1" in done["detected_edge_cases"]


async def test_restart_interrupted_run_resumes_from_checkpoint(api):
    """Simulate a crash after N3: row left RUNNING with checkpoints -> reconcile -> retry runs N4..N7 only."""
    import app.main as main_mod
    from app import database as dbm
    from app.models import Run as R

    rid = (await api.post("/api/runs", json={"company_name": "Stripe", "description": "Online payments infrastructure for internet businesses",
                                            "outreach_intent": "Selling on-call tooling"})).json()["run_id"]
    done = await wait_status(api, rid, {"COMPLETED"})
    async with dbm.session() as s:  # rewind to "crashed during N4"
        r = await s.get(R, rid)
        r.status, r.last_completed_node = "RUNNING", "N3"
        r.raw_signals_json = r.verified_signals_json = r.draft_candidate_json = r.output_draft_json = None
        r.audit_retry_count = 0
        await s.commit()
    assert rid in await main_mod.reconcile_orphaned_runs()
    run = (await api.get(f"/api/runs/{rid}")).json()
    assert run["status"] == "INTERRUPTED" and run["events"][-1]["event_type"] == "SYSTEM_RECOVERY_RECONCILED"
    r = await api.post(f"/api/runs/{rid}/retry")
    assert r.json()["resume_at"] == "N4"
    final = await wait_status(api, rid, {"COMPLETED", "FAILED"})
    assert final["status"] == "COMPLETED" and final["output"]["evidence_alignment_score"] == 1.0
    n_profiled = sum(e["event_type"] == "INPUT_PROFILED" for e in final["events"])
    assert n_profiled == 1
