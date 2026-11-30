"""Pydantic v2 domain, LLM-output and API schemas (SRS §4, §6, TDR B*)."""
from __future__ import annotations

import re
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f​-‍﻿]")

Tier = Literal["TIER_1_EVENT", "TIER_2_HIRING", "TIER_3_POSITIONING"]
VerificationStatus = Literal["SUPPORTED", "PARTIALLY_SUPPORTED", "UNSUPPORTED"]
AuditAction = Literal["KEEP", "REWRITE", "REMOVE"]
Score = Field(ge=0.0, le=1.0)


# ---------------------------------------------------------------- API inputs
class RunCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    company_name: str = Field(min_length=1, max_length=120)
    description: Optional[str] = Field(default="", max_length=500)
    outreach_intent: str = Field(min_length=5, max_length=500)

    @field_validator("company_name", "description", "outreach_intent", mode="before")
    @classmethod
    def _clean(cls, v):  # TDR E9: strip control chars, collapse whitespace
        if v is None:
            return ""
        if not isinstance(v, str):
            return v
        return " ".join(_CTRL.sub("", v).split())

    @field_validator("company_name", "outreach_intent")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("must not be blank")
        return v


class ResolveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    candidate_id: str = Field(pattern=r"^E[1-9]$")


# ---------------------------------------------------------------- LLM tool schemas
class TypoCheckSchema(BaseModel):
    """N1: does the company name look like a misspelling of a well-known organisation?"""

    suspected_typo: bool
    canonical_candidate: Optional[str] = Field(default=None, description="Correctly spelled name, or null")
    reasoning: str


class CandidateEntity(BaseModel):
    canonical_name: str
    domain: Optional[str] = Field(default=None, description="Bare corporate hostname, e.g. stripe.com, or null")
    industry: str
    hq_location: str
    summary: str
    name_match_score: float = Score
    description_alignment_score: float = Score
    intent_plausibility_score: float = Score
    web_authority_score: float = Score
    supporting_urls: list[str]
    reasoning: str


class CandidateExtractionSchema(BaseModel):
    """N3: up to 4 distinct real organisations found in the evidence."""

    candidates: list[CandidateEntity] = Field(max_length=4)


class ExtractedSignal(BaseModel):
    tier: Tier
    title: str
    source_url: str
    quote_snippet: str = Field(description="Exact verbatim passage copied from the evidence")
    intent_bridge_score: float = Score
    conflict_group: Optional[str] = Field(
        default=None, description="Same short label on signals that state contradictory values"
    )


class SignalExtractionSchema(BaseModel):
    signals: list[ExtractedSignal]


class OutreachDraftLLM(BaseModel):
    subject_a: str
    subject_b: str
    email_body_cited: str
    linkedin_note: str
    hook_rationale: str


class ClaimAuditItem(BaseModel):
    """The 8-field Claim Verification Contract (SRS N7)."""

    claim_id: str
    claim_text: str
    source_id: Optional[str] = None
    supporting_quote: Optional[str] = None
    verification_status: VerificationStatus
    confidence: float = Score
    action: AuditAction
    rationale: str


class ClaimAuditReportSchema(BaseModel):
    claims: list[ClaimAuditItem]


# ---------------------------------------------------------------- domain records
class InputProfile(BaseModel):
    raw_name: str
    clean_stem: str
    description: str
    outreach_intent: str
    is_sparse_description: bool
    context_keywords: list[str]
    suspected_typo: bool = False
    canonical_candidate: Optional[str] = None
    typo_similarity: Optional[float] = None
    typo_reasoning: Optional[str] = None

    @property
    def best_name(self) -> str:
        return self.canonical_candidate if self.suspected_typo and self.canonical_candidate else self.clean_stem


class SearchResult(BaseModel):
    url: str
    title: str = ""
    content: str = ""
    raw_content: Optional[str] = None
    score: float = 0.0
    published_at: Optional[str] = None
    scraped_at: str
    track: str = ""


class ScoredCandidate(CandidateEntity):
    candidate_id: str
    s_total: float
    rejection_reason: Optional[str] = None


class SourceDocument(BaseModel):
    source_id: str
    url: str
    title: str = ""
    text: str
    published_at: Optional[str] = None
    scraped_at: str
    origin: Literal["tavily", "scrape"]
    tier_hint: Tier


class VerifiedSignal(BaseModel):
    id: str
    tier: Tier
    title: str
    source_url: str
    quote_snippet: str
    published_at: Optional[str] = None
    scraped_at: str
    is_historical: bool = False
    intent_bridge_score: float
    source_authority: Literal["official", "news", "aggregator"]
    rank_score: float = 0.0
    conflict_note: Optional[str] = None


class OutreachDraftCandidate(OutreachDraftLLM):
    email_body_clean: str
    constraint_warnings: list[str] = []


class OutputDraft(BaseModel):
    draft: OutreachDraftCandidate
    claims: list[ClaimAuditItem]
    evidence_alignment_score: float
    grounding_disclaimer: str
    primary_hook_id: Optional[str]
    secondary_hook_id: Optional[str]
    pruned_claim_ids: list[str] = []
    warnings: list[str] = []
