"""Unit: canonical formulas, tie-breaker isolation, threshold boundaries (SRS §2.1)."""
import pytest

from app.agent.scoring import compute_candidate_score, evaluate_entity_gate, is_sparse, rank_signal, sort_candidates


def sub(n, d, i):
    return {"name_match_score": n, "description_alignment_score": d, "intent_plausibility_score": i}


def c(cid, s, auth=0.5):
    return {"candidate_id": cid, "canonical_name": cid, "s_total": s, "web_authority_score": auth}


def test_standard_formula_exact():
    assert compute_candidate_score(sub(1.0, 0.9, 0.62), is_sparse=False) == round(0.30 + 0.405 + 0.155, 4) == 0.86


def test_sparse_formula_exact():
    assert compute_candidate_score(sub(1.0, 0.2, 0.9), is_sparse=True) == round(0.30 + 0.03 + 0.495, 4)


def test_empty_description_forces_desc_zero():
    assert compute_candidate_score(sub(1.0, 0.99, 1.0), is_sparse=True, description_empty=True) == 0.85


def test_sparse_threshold_is_15_chars():
    assert is_sparse("") and is_sparse("   ") and is_sparse("a" * 14) and not is_sparse("a" * 15)


def test_auth_never_added_to_total():
    s1 = compute_candidate_score({**sub(0.5, 0.5, 0.5), "web_authority_score": 1.0}, False)
    s2 = compute_candidate_score({**sub(0.5, 0.5, 0.5), "web_authority_score": 0.0}, False)
    assert s1 == s2 == 0.5


@pytest.mark.parametrize("bad", [-0.01, 1.01])
def test_out_of_range_sub_score_rejected(bad):
    with pytest.raises(ValueError):
        compute_candidate_score(sub(bad, 0.5, 0.5), False)


def test_gate_no_candidates_is_unverifiable():
    assert evaluate_entity_gate([]).route == "UNVERIFIABLE_ENTITY"


@pytest.mark.parametrize("s1,route", [(0.3499, "UNVERIFIABLE_ENTITY"), (0.35, "AWAITING_DISAMBIGUATION"),
                                      (0.6499, "AWAITING_DISAMBIGUATION"), (0.65, "LOCKED")])
def test_single_candidate_boundaries(s1, route):
    assert evaluate_entity_gate([c("E", s1)]).route == route


def test_margin_float_boundary_locks():
    # 0.87 - 0.65 == 0.21999999999999997 in IEEE float; spec semantics demand >= 0.22 -> lock (TDR A1)
    g = evaluate_entity_gate([c("A", 0.87), c("B", 0.65)])
    assert g.margin == 0.22 and g.route == "LOCKED"


def test_margin_just_below_pauses():
    assert evaluate_entity_gate([c("A", 0.87), c("B", 0.6501)]).route == "AWAITING_DISAMBIGUATION"


def test_high_score_but_low_margin_pauses_ec1():
    g = evaluate_entity_gate([c("Pune", 0.80), c("Google LLC", 0.74)])
    assert g.route == "AWAITING_DISAMBIGUATION" and "margin" in g.reason


def test_good_margin_but_low_top_pauses():
    assert evaluate_entity_gate([c("A", 0.60), c("B", 0.10)]).route == "AWAITING_DISAMBIGUATION"


def test_lock_logs_rejections_with_deficit():
    g = evaluate_entity_gate([c("A", 0.90), c("B", 0.40), c("C", 0.20)])
    assert g.route == "LOCKED" and [r["candidate_id"] for r in g.rejections] == ["B", "C"]
    assert g.rejections[0]["gap_to_top"] == 0.5 and g.rejections[0]["margin_deficit"] == 0.0


def test_tiebreak_only_within_delta():
    ordered, applied = sort_candidates([c("A", 0.700, auth=0.1), c("B", 0.695, auth=0.9)])
    assert applied and [x["candidate_id"] for x in ordered] == ["B", "A"]
    ordered, applied = sort_candidates([c("A", 0.70, auth=0.1), c("B", 0.69, auth=0.9)])  # delta 0.01 is NOT < 0.01
    assert not applied and ordered[0]["candidate_id"] == "A"


def test_tiebreak_does_not_alter_scores_and_forces_hitl():
    a, b = c("A", 0.900, auth=0.1), c("B", 0.895, auth=0.9)
    g = evaluate_entity_gate([a, b])
    assert g.tie_break_applied and g.ordered[0]["candidate_id"] == "B"
    assert (a["s_total"], b["s_total"]) == (0.9, 0.895)
    assert g.route == "AWAITING_DISAMBIGUATION"  # a tie can never clear the 0.22 margin


def test_tiebreak_equal_auth_keeps_stable_order():
    ordered, _ = sort_candidates([c("A", 0.8, 0.5), c("B", 0.8, 0.5)])
    assert ordered[0]["candidate_id"] == "A"


def test_signal_rank_formula():
    assert rank_signal("TIER_1_EVENT", 0.5) == round(0.40 * 1.0 + 0.60 * 0.5, 4)
    assert rank_signal("TIER_3_POSITIONING", 1.0) == round(0.40 * 0.4 + 0.60, 4)
