# SignalTrace — Technical Decision Record (approved 2026-11-29)

Sources: `ASA Case Study — Candidate Guide.pdf` (problem framing, PS-3) and
`SRS document for case study.pdf` v2.0 (authoritative spec). This file is the
assumption log the case study asks for ("make an assumption, note it").

All recommendations below were approved as proposed.

## A. Contradictions & thresholds
- A1 Gate margin computed as `round(s1 - s2, 4)`; all comparisons on 4-dp values (float `0.87-0.65 = 0.2199…` bug).
- A2 Sort by S_total desc (stable); only C1 vs C2 compared for tie-break: `|Δ| < 0.01` and auth₂ > auth₁ → swap. A swap implies margin < 0.22 → always HITL; tie-break picks the pre-selected HITL option.
- A3 §2.1 gate rules override the EC-1 table (lock needs S1 ≥ 0.65 AND margin ≥ 0.22).
- A4 Tests cover 3 routes + sparse-weight switch + auto-correct flag.
- A5 Every numeric threshold is a named constant in `config.py`, values unchanged from SRS.
- A6 EC-4 subpages discovered from homepage links matching {about, company, capabilities, industries, product(s), solutions, customers}; max 2.
- A7 Track B uses `-wikipedia` (N2 spec), no invented negative terms.
- A8 Recovery error_reason: "Server restarted during active execution".
- A9 S_desc forced to 0.00 in Python when description empty.
- A10 Pytest pins sub-scores for exact routing; live acceptance checks route consistent with recorded scores.
- A11 After the single remediation retry, sentences carrying non-SUPPORTED claims are pruned deterministically (`CLAIM_SENTENCE_PRUNED`); score then 1.00; `WORD_COUNT_BELOW_MIN` warning if body < 90 words.

## B. Data contracts
- B1 Extra run columns: raw_search_results_json, raw_signals_json, draft_candidate_json, audit_retry_count, selected_candidate_id.
- B2 Candidates carry `candidate_id` E1..E4; `/resolve` body `{candidate_id}`.
- B3 VerifiedSignal: id, tier, title, source_url, quote_snippet, published_at?, scraped_at, is_historical, intent_bridge_score, source_authority, conflict_note?.
- B4 Tiers: TIER_1_EVENT, TIER_2_HIRING, TIER_3_POSITIONING.
- B5 tier_weight T1=1.0, T2=0.7, T3=0.4; intent_bridge_score from LLM.
- B6 S-ids assigned after provenance guard + ranking (S1 = primary hook).
- B7 Draft fields: subject_a, subject_b, email_body_cited, email_body_clean, linkedin_note, hook_rationale. Clean body = deterministic strip of [S#] tags.
- B8 Word count measured on clean body.
- B9 Tier-1 requires known published_at ≤ 180 d; undated → TIER_3, temporal words forbidden.
- B10 Orchestrator records EC-1..EC-5 in detected_edge_cases_json.
- B11 context_keywords = top-4 non-stopword description tokens; best_name = canonical_candidate if typo else clean_stem; Track C `site:linkedin.com/company`.
- B12 "Relevant" Tier-1/2 result = title/content contains canonical name (casefold).
- B13 One normalize() (NFKC, casefold, whitespace collapse, quote/dash unification) for N5 and N7 substring checks.
- B14 elapsed_ms from run created_at; total_duration_ms = active node time only.
- B15 Auditor audits claims about the target org only (not the SDR's pitch/CTA).

## C. API / events / state
- C1 `POST /api/runs` → 201 `{run_id,status,stream_url}`; errors `{detail,code}`; `GET /api/runs?limit&offset`; `/health` at root.
- C2/C3 Transitions: QUEUED→RUNNING; RUNNING→{AWAITING_DISAMBIGUATION, COMPLETED, UNVERIFIABLE_ENTITY, FAILED, INTERRUPTED}; AWAITING→QUEUED (resolve); INTERRUPTED/FAILED→QUEUED (retry). Else 409.
- C4 Added events: RUN_QUEUED, RUN_STARTED, NODE_RESUMED, RUN_FAILED[HALT], SPARSE_DISCOVERY_MODE[DECISION], SSRF_BLOCKED[SECURITY], INJECTION_FENCE_ESCAPED[SECURITY], CLAIM_SENTENCE_PRUNED[VERIFY], WORD_COUNT_BELOW_MIN[VERIFY]. Recovery event node = "SYSTEM".
- C5 UI filters include all 7 levels.
- C6 SSE: `event: end` on terminal/paused; 15 s heartbeat; Last-Event-ID beats ?after_seq.
- C7 audit_retry_count persisted.

## D. Errors & recovery
- D1 All N2 search tracks failing → FAILED (not UNVERIFIABLE).
- D2 LLM: 60 s timeout, up to 3 exponential-backoff retries (2s/4s/8s) on transient 429/503, one repair attempt on validation failure, then FAILED.
- D3 Zero grounded signals → FAILED (`NO_GROUNDED_SIGNALS`), no draft.
- D4 N6 constraint check + 1 regeneration, then warning.
- D5 Out-of-range sub-scores → validation error → repair path.
- D6 Max 20 pending runs → 429.
- D7 Bounded subscriber queues; overflow drops subscriber; client replays from DB.
- D8 Per-run asyncio.Lock for sequence assignment.

## E. Security
- E1 Connections pinned to the validated IP (no DNS-rebinding TOCTOU).
- E2 Reject `not ip.is_global` + IPv4-mapped IPv6 unwrap.
- E3 resolved domain must appear in a search-returned URL.
- E4 Ports 80/443 only. E5 512 KB cap on decoded bytes; text/html only.
- E6 Redaction also on error_reason / API responses; patterns: configured keys, Bearer, AIza…, tvly-….
- E7 Only http(s) hrefs rendered. E9 Inputs stripped of quotes/control chars before query building.
- E10 Fence-escape match is case/whitespace-insensitive. E11 Subpages: same host or www variant.
- H3 (replaces E8) Public deployment gated by shared `ACCESS_TOKEN` + per-IP rate limit; CORS restricted.

## F. Stack
- F1/DECIDE-5 Default model `gemini-3.5-flash-lite` (env `GEMINI_MODEL`).
- F2 Fakes only inside pytest for fault injection; `pytest -m live` hits real APIs.
- F3 Tier-1 = Tavily topic=news, days=180; include_raw_content on.
- F4 trafilatura 2.x Document object handled. F5 sse-starlette. F6 InterruptedBanner.tsx included. F7 5 presets (EC-5 typed manually).
- **F9 (amended)** Provider switched to Google Gemini via `google-genai` SDK (`client.aio.models.generate_content`) using `types.GenerateContentConfig(system_instruction=..., response_mime_type="application/json", response_json_schema=schema_cls.model_json_schema())` with `temperature` omitted (deprecated in Gemini 3.5/3.6). Outputs are validated via `schema_cls.model_validate_json(response.text)` with token counts from `response.usage_metadata`, preserving the same structured-output contract. Includes bounded exponential backoff (up to 3 retries: 2s/4s/8s) for transient 429 (`RESOURCE_EXHAUSTED`) and 503 errors, plus `finish_reason` block/empty-response handling.

## H. Case-study alignment
- H1/DECIDE-6 Prospect = account (company-level); SDR chooses the contact. Stated assumption.
- H2/DECIDE-7 Hosted as one container with a persistent disk (Dockerfile provided).
- H4 N1→N7 stage stepper + status counts on run history (UI only).
- H5 Video: happy path + EC-1 + EC-3.
- H6 Phase 4 exit includes a live API happy path.
