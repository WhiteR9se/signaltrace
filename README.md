# SignalTrace — Agentic GTM Personalised Outreach Engine (Zamp ASA, PS-3)

Given a company name, an optional description and the SDR's outreach intent, SignalTrace
resolves the real company, mines live public signals, picks a hook, writes a cited outreach draft,
and audits every factual claim against verbatim source quotes.

- Spec: `SRS document for case study.pdf` (v2.0)
- Decisions and assumptions: [`docs/TDR.md`](docs/TDR.md)

## Build status

| Phase | Scope | Status |
|---|---|---|
| 0 | Scaffold (FastAPI `/health`, Vite + React + TS + Tailwind) | ✅ done |
| 1 | SQLite WAL, crash reconciliation, secret-redacting telemetry bus | ✅ tests green |
| 2 | Tavily adapter, SSRF-safe scraper, Anthropic structured client | ✅ tests green |
| 3 | Canonical scoring + nodes N1–N3 (EC-1, EC-2, EC-3, EC-5) | ✅ tests green |
| 4 | Nodes N4–N7 (EC-4, staleness, conflicts, claim audit + remediation) | ✅ offline tests green · ⛔ live checks not run (no API keys) |
| 5 | REST + SSE routes (`app/api/routes.py`), full 8-module suite | ❌ not built (`routes.py` is an empty router) |
| 6 | React workbench UI, 12-point acceptance checklist | ❌ not built (frontend is a scaffold page) |

The pipeline (N1→N7, orchestrator, checkpointing, HITL resolve, retry) is implemented and tested
offline: 92 tests. It has **not yet been run against the live Tavily/Anthropic APIs**, and there is no
HTTP API or UI to drive it yet.

## Setup

Needs Python 3.11+ and Node 20.19+.

```bash
cd backend
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env        # then fill in ANTHROPIC_API_KEY and TAVILY_API_KEY
```

```bash
cd frontend
npm install
npm run build               # type-checks and builds the scaffold
```

## Running

```bash
cd backend
.venv/bin/uvicorn app.main:app --reload      # GET http://127.0.0.1:8000/health -> {"status":"ok"}
```

## Tests

```bash
cd backend
.venv/bin/python -m pytest -v          # offline suite (fakes only for fault injection)
.venv/bin/python -m pytest -m live -v  # live checks; needs real keys in backend/.env
```

## Layout

```
backend/app/
  config.py            every SRS constant/threshold, named (0.35 / 0.65 / 0.22 / 0.01 / 180 …)
  database.py models.py SQLite WAL engine, runs + telemetry_events (UNIQUE run_id+sequence_num)
  telemetry.py         redacting TelemetryEmitter + in-process pub/sub bus
  main.py              FastAPI app, lifespan reconciles orphaned runs -> INTERRUPTED
  tools/search.py      Tavily client, URL canonicalisation + dedup
  tools/scraper.py     SSRF-safe scraper (IP pinning, redirect re-validation, 512 KB cap, SPA fallback)
  tools/llm.py         Claude structured outputs -> validated Pydantic instance + token counts
  agent/scoring.py     S_total formula, tie-break, three-way gate
  agent/prompts.py     <untrusted_web_evidence> fencing + system prompts
  agent/nodes.py       N1–N7
  agent/orchestrator.py checkpointed state machine, Semaphore(3), HITL resolve, retry/resume
backend/tests/         scoring, adapters, state machine, auditor, security
docs/TDR.md            approved decision record (assumption log)
```

## Notable decision

The SRS asks for forced `tool_choice`. `claude-sonnet-5-5` rejects that, so LLM calls use the SDK's
structured outputs (`beta.messages.parse`) with server-side refusal fallback on. See TDR F9.

## Next steps

1. Add keys and run `pytest -m live` plus one live Stripe run (Phase 4 live gate).
2. Phase 5: wire `POST/GET /api/runs`, `/stream` (SSE + Last-Event-ID), `/resolve`, `/retry`;
   add `test_api.py`, `test_sse.py`, `test_resilience.py`.
3. Phase 6: build the workbench components listed in SRS §7 and run the acceptance checklist.
