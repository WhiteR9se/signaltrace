export type RunStatus =
  | "QUEUED" | "RUNNING" | "AWAITING_DISAMBIGUATION" | "COMPLETED"
  | "UNVERIFIABLE_ENTITY" | "INTERRUPTED" | "FAILED";

export type Level = "INFO" | "TOOL" | "LLM" | "DECISION" | "VERIFY" | "SECURITY" | "HALT";
export const LEVELS: Level[] = ["INFO", "TOOL", "LLM", "DECISION", "VERIFY", "SECURITY", "HALT"];
export const NODES = ["N1", "N2", "N3", "N4", "N5", "N6", "N7"] as const;
export const NODE_LABELS: Record<string, string> = {
  N1: "Input profiler", N2: "Discovery", N3: "Entity gate", N4: "Signal mining",
  N5: "Hook selection", N6: "Draft", N7: "Claim audit",
};

export interface TelemetryEvent {
  run_id: string;
  sequence_num: number;
  timestamp: string;
  elapsed_ms: number;
  node: string;
  level: Level;
  event_type: string;
  summary: string;
  metrics: Record<string, unknown> | null;
  payload: unknown;
}

export interface RunSummary {
  id: string;
  created_at: string;
  updated_at: string;
  status: RunStatus;
  last_completed_node: string | null;
  input_company_name: string;
  canonical_name: string | null;
  detected_edge_cases: string[];
  evidence_alignment_score: number | null;
  error_reason: string | null;
  total_duration_ms: number;
  total_tokens: number;
}

export interface RunList {
  items: RunSummary[];
  total: number;
  counts: Partial<Record<RunStatus, number>>;
}

export interface Candidate {
  candidate_id: string;
  canonical_name: string;
  domain: string | null;
  industry: string;
  hq_location: string;
  summary: string;
  name_match_score: number;
  description_alignment_score: number;
  intent_plausibility_score: number;
  web_authority_score: number;
  supporting_urls: string[];
  reasoning: string;
  s_total: number;
  rejection_reason: string | null;
}

export interface Gate {
  route: string;
  margin: number | null;
  tie_break_applied: boolean;
  reason: string;
  weights: { name: number; desc: number; intent: number };
  thresholds: Record<string, number>;
}

export interface InputProfile {
  raw_name: string;
  clean_stem: string;
  is_sparse_description: boolean;
  suspected_typo: boolean;
  canonical_candidate: string | null;
  typo_similarity: number | null;
  typo_reasoning: string | null;
}

export interface VerifiedSignal {
  id: string;
  tier: "TIER_1_EVENT" | "TIER_2_HIRING" | "TIER_3_POSITIONING";
  title: string;
  source_url: string;
  quote_snippet: string;
  published_at: string | null;
  scraped_at: string;
  is_historical: boolean;
  intent_bridge_score: number;
  source_authority: string;
  rank_score: number;
  conflict_note: string | null;
}

export interface ClaimAudit {
  claim_id: string;
  claim_text: string;
  source_id: string | null;
  supporting_quote: string | null;
  verification_status: "SUPPORTED" | "PARTIALLY_SUPPORTED" | "UNSUPPORTED";
  confidence: number;
  action: "KEEP" | "REWRITE" | "REMOVE";
  rationale: string;
}

export interface OutputDraft {
  draft: {
    subject_a: string;
    subject_b: string;
    email_body_cited: string;
    email_body_clean: string;
    linkedin_note: string;
    hook_rationale: string;
    constraint_warnings: string[];
  };
  claims: ClaimAudit[];
  evidence_alignment_score: number;
  grounding_disclaimer: string;
  primary_hook_id: string | null;
  secondary_hook_id: string | null;
  pruned_claim_ids: string[];
  warnings: string[];
}

export interface RunDetail extends RunSummary {
  input: { company_name: string; description: string; outreach_intent: string };
  input_profile: InputProfile | null;
  candidates: Candidate[];
  gate: Gate | null;
  resolved_entity: Candidate | null;
  selected_candidate_id: string | null;
  verified_signals: VerifiedSignal[];
  primary_hook_id: string | null;
  secondary_hook_id: string | null;
  output: OutputDraft | null;
  audit_retry_count: number;
  events: TelemetryEvent[];
}

export interface RunInput {
  company_name: string;
  description: string;
  outreach_intent: string;
}

export const ACTIVE: RunStatus[] = ["QUEUED", "RUNNING"];
