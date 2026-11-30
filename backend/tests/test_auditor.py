"""Grounding: extrapolative / fabricated claims are rejected or rewritten (Phase 4 exit gate)."""
import json

import pytest

from app.agent.nodes import quote_in, verify_claims
from app.schemas import ClaimAuditReportSchema, VerifiedSignal
from tests.pipeline import HIRING_QUOTE, claim, draft, email, llm_script, run_pipeline
from tests.fakes import FakeLLM

EXTRAPOLATED = "Acme is rapidly expanding its engineering department [S1]."
REWRITTEN = "Acme is currently hiring five backend engineers [S1]."


async def test_extrapolative_claim_caught_rewritten_and_remediated(db, emitter):
    llm = FakeLLM(llm_script(
        drafts=[draft(email(EXTRAPOLATED)), draft(email(REWRITTEN))],
        audits=[
            ClaimAuditReportSchema(claims=[claim("C1", "Acme is rapidly expanding its engineering department", "S1",
                                                 "currently hiring five backend engineers", "PARTIALLY_SUPPORTED")]),
            ClaimAuditReportSchema(claims=[claim("C1", "Acme is currently hiring five backend engineers", "S1",
                                                 "currently hiring five backend engineers", "SUPPORTED")]),
        ],
    ))
    run, types, evs, _, _ = await run_pipeline(emitter, llm)
    assert run.status == "COMPLETED", run.error_reason
    i_trig = types.index("CLAIM_REMEDIATION_TRIGGERED")
    trig = evs[i_trig]
    instr = json.loads(trig.payload_json)["instructions"][0]
    assert instr["action"] == "REWRITE" and HIRING_QUOTE in instr["instruction"]
    assert types.count("DRAFT_SYNTHESIZED") == 2 and types.count("PROVENANCE_AUDITED") == 1
    assert types[i_trig + 1] == "DRAFT_SYNTHESIZED"
    # the remediation pass actually received the REWRITE instruction
    n6_prompts = [u for name, _, u in llm.calls if name == "OutreachDraftLLM"]
    assert "REMEDIATION REQUIRED" in n6_prompts[-1] and "rapidly expanding" in n6_prompts[-1]
    out = json.loads(run.output_draft_json)
    assert out["evidence_alignment_score"] == 1.0
    assert "rapidly" not in out["draft"]["email_body_cited"] and "hiring five backend engineers" in out["draft"]["email_body_clean"]
    assert out["claims"][0]["verification_status"] == "SUPPORTED" and out["claims"][0]["action"] == "KEEP"
    assert run.audit_retry_count == 1 and run.last_completed_node == "N7"
    assert "[S1]" not in out["draft"]["email_body_clean"]


async def test_fabricated_claim_with_fake_quote_is_downgraded_then_pruned(db, emitter):
    fabricated = "Acme was named the fastest-growing fintech of 2026 [S1]."
    body = email(f"{REWRITTEN} {fabricated}")
    fake_support = claim("C2", "Acme was named the fastest-growing fintech of 2026", "S1", "fastest-growing fintech of 2026", "SUPPORTED")
    good = claim("C1", "Acme is currently hiring five backend engineers", "S1", "currently hiring five backend engineers", "SUPPORTED")
    llm = FakeLLM(llm_script(drafts=[draft(body)], audits=[ClaimAuditReportSchema(claims=[good, fake_support])]))
    run, types, evs, _, _ = await run_pipeline(emitter, llm)
    assert run.status == "COMPLETED"
    assert "CLAIM_DOWNGRADED" in types and "CLAIM_REMEDIATION_TRIGGERED" in types and "CLAIM_SENTENCE_PRUNED" in types
    out = json.loads(run.output_draft_json)
    assert "fastest-growing" not in out["draft"]["email_body_cited"]
    assert out["pruned_claim_ids"] == ["C2"] and out["evidence_alignment_score"] == 1.0
    c2 = next(c for c in out["claims"] if c["claim_id"] == "C2")
    assert c2["verification_status"] == "UNSUPPORTED" and c2["action"] == "REMOVE" and "Programmatic downgrade" in c2["rationale"]


def test_verify_claims_rules():
    sig = VerifiedSignal(id="S1", tier="TIER_2_HIRING", title="t", source_url="https://x.com", quote_snippet=HIRING_QUOTE,
                         scraped_at="t", intent_bridge_score=0.5, source_authority="news")
    claims = [
        claim("C1", "x", "S1", "hiring five backend engineers", "SUPPORTED"),
        claim("C2", "x", "S9", "hiring five backend engineers", "SUPPORTED"),       # unknown source
        claim("C3", "x", "S1", "hiring ten engineers", "SUPPORTED"),                 # not a substring
        claim("C4", "x", None, None, "UNSUPPORTED"),
    ]
    claims[3] = claims[3].model_copy(update={"action": "KEEP"})  # inconsistent action from LLM gets corrected
    out = [c for c, _ in verify_claims(claims, [sig])]
    assert [(c.verification_status, c.action) for c in out] == [
        ("SUPPORTED", "KEEP"), ("UNSUPPORTED", "REMOVE"), ("UNSUPPORTED", "REMOVE"), ("UNSUPPORTED", "REMOVE")]


def test_quote_normalisation():
    assert quote_in("“Hiring five backend engineers.”", "The company is currently hiring   five backend engineers.")
    assert not quote_in("hiring six", HIRING_QUOTE) and not quote_in("", HIRING_QUOTE)


@pytest.mark.live
async def test_live_claude_classifies_extrapolation_as_partial():
    """Live: the real auditor prompt must classify the SRS canonical example as PARTIALLY_SUPPORTED/REWRITE."""
    from app.agent import prompts
    from app.agent.nodes import _signal_blocks
    from app.config import get_settings
    from app.tools.llm import AnthropicStructuredClient

    s = get_settings()
    llm = AnthropicStructuredClient(s.ANTHROPIC_API_KEY, s.ANTHROPIC_MODEL)
    sig = VerifiedSignal(id="S1", tier="TIER_2_HIRING", title="Hiring", source_url="https://acme.com/careers",
                         quote_snippet=HIRING_QUOTE, scraped_at="t", intent_bridge_score=0.8, source_authority="official")
    res = await llm.generate_structured(
        prompts.AUDIT_SYSTEM,
        f"Target company: Acme\nSender's own pitch: observability tooling\n\nVERIFIED SIGNALS:\n{_signal_blocks([sig])}\n\n"
        f"EMAIL TO AUDIT (cited version):\nHi there, I noticed Acme is rapidly expanding its engineering department [S1]. "
        "We help teams like yours keep on-call sane. Open to a chat?",
        ClaimAuditReportSchema,
    )
    rel = [c for c in res.parsed.claims if "expand" in c.claim_text.lower()]
    assert rel, res.parsed
    assert rel[0].verification_status == "PARTIALLY_SUPPORTED" and rel[0].action == "REWRITE"
