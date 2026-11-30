"""Canonical deterministic scoring + gate (SRS §2.1, TDR A1/A2/A9)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from app.config import (
    CONFIDENT_LOCK_SCORE,
    DISAMBIGUATION_MARGIN,
    MIN_VIABLE_SCORE,
    SCORE_DECIMALS,
    SPARSE_WEIGHTS,
    STANDARD_WEIGHTS,
    TIE_BREAKER_DELTA,
)


def r4(x: float) -> float:
    return round(x + 0.0, SCORE_DECIMALS)


def is_sparse(description: str | None) -> bool:
    from app.config import SPARSE_DESCRIPTION_CHARS

    return len((description or "").strip()) < SPARSE_DESCRIPTION_CHARS


def compute_candidate_score(sub_scores: dict, is_sparse: bool, description_empty: bool = False) -> float:
    """S_total = round(w_n*S_name + w_d*S_desc + w_i*S_intent, 4); S_auth is never added."""
    s_name = float(sub_scores["name_match_score"])
    s_desc = 0.0 if description_empty else float(sub_scores["description_alignment_score"])
    s_int = float(sub_scores["intent_plausibility_score"])
    for v in (s_name, s_desc, s_int):
        if not 0.0 <= v <= 1.0:
            raise ValueError(f"sub-score {v} outside [0,1]")
    wn, wd, wi = SPARSE_WEIGHTS if is_sparse else STANDARD_WEIGHTS
    return r4(wn * s_name + wd * s_desc + wi * s_int)


Route = Literal["UNVERIFIABLE_ENTITY", "AWAITING_DISAMBIGUATION", "LOCKED"]


@dataclass
class GateDecision:
    route: Route
    ordered: list[dict]
    margin: float | None
    tie_break_applied: bool
    reason: str
    rejections: list[dict] = field(default_factory=list)


def sort_candidates(cands: list[dict]) -> tuple[list[dict], bool]:
    """Primary key S_total desc (stable). web_authority_score is consulted ONLY for C1 vs C2 when
    |S1 - S2| < TIE_BREAKER_DELTA (TDR A2: a tolerance-based comparator is not a total order)."""
    ordered = sorted(cands, key=lambda c: -c["s_total"])
    applied = False
    if len(ordered) >= 2:
        c1, c2 = ordered[0], ordered[1]
        if r4(abs(c1["s_total"] - c2["s_total"])) < TIE_BREAKER_DELTA:
            applied = True
            if c2["web_authority_score"] > c1["web_authority_score"]:
                ordered[0], ordered[1] = c2, c1
    return ordered, applied


def evaluate_entity_gate(cands: list[dict]) -> GateDecision:
    """Apply the three routing rules of SRS §2.1 in order. Each cand needs s_total + web_authority_score."""
    if not cands:
        return GateDecision("UNVERIFIABLE_ENTITY", [], None, False, "No candidate organisations found (n == 0)")
    ordered, tb = sort_candidates(cands)
    s1 = ordered[0]["s_total"]
    margin = r4(s1 - ordered[1]["s_total"]) if len(ordered) >= 2 else None

    if s1 < MIN_VIABLE_SCORE:
        return GateDecision("UNVERIFIABLE_ENTITY", ordered, margin, tb,
                            f"Top score {s1:.4f} < MIN_VIABLE_SCORE {MIN_VIABLE_SCORE}")
    low_margin = margin is not None and margin < DISAMBIGUATION_MARGIN
    low_conf = s1 < CONFIDENT_LOCK_SCORE
    if low_margin or low_conf:
        parts = []
        if low_margin:
            parts.append(f"margin {margin:.4f} < {DISAMBIGUATION_MARGIN}")
        if low_conf:
            parts.append(f"top score {s1:.4f} < {CONFIDENT_LOCK_SCORE}")
        return GateDecision("AWAITING_DISAMBIGUATION", ordered, margin, tb, "; ".join(parts))

    rejections = []
    for c in ordered[1:]:
        gap = r4(s1 - c["s_total"])
        rejections.append({
            "candidate_id": c.get("candidate_id"), "canonical_name": c.get("canonical_name"),
            "s_total": c["s_total"], "gap_to_top": gap,
            "margin_deficit": r4(DISAMBIGUATION_MARGIN - gap) if gap < DISAMBIGUATION_MARGIN else 0.0,
            "reason": f"Scored {c['s_total']:.4f}, {gap:.4f} below locked entity",
        })
    return GateDecision("LOCKED", ordered, margin, tb,
                        f"Top score {s1:.4f} >= {CONFIDENT_LOCK_SCORE} and "
                        + (f"margin {margin:.4f} >= {DISAMBIGUATION_MARGIN}" if margin is not None else "single candidate"),
                        rejections)


def rank_signal(tier: str, intent_bridge_score: float) -> float:
    from app.config import RANK_INTENT_WEIGHT, RANK_TIER_WEIGHT, TIER_WEIGHTS

    return r4(RANK_TIER_WEIGHT * TIER_WEIGHTS[tier] + RANK_INTENT_WEIGHT * intent_bridge_score)
