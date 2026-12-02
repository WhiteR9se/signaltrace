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
| 2 | Tavily adapter, SSRF-safe scraper, Gemini structured client | ✅ tests green |
| 3 | Canonical scoring + nodes N1–N3 (EC-1, EC-2, EC-3, EC-5) | ✅ tests green |
| 4 | Nodes N4–N7 (EC-4, staleness, conflicts, claim audit + remediation) | ✅ offline tests green · ⛔ live checks not run (no API keys) |
| 5 | REST + gap-free SSE (`app/api/routes.py`), 8-module suite | ✅ 131 tests green · end-to-end over real HTTP with dummy providers |
| 6 | React workbench (form, presets, history, stepper, telemetry console, HITL card, retry banner, draft + claim audit + source ledger) | ✅ `npm run build` clean · clicked through in a browser against dummy providers |

**What is verified without keys:** the whole stack (API, orchestrator, checkpointing, SQLite, SSE
replay/reconnect, crash recovery, UI) runs end to end against *dummy* Tavily/Gemini/web providers
(`backend/tests/dummy_providers.py`). All 6 scenarios (Stripe, Google Systems HITL, Linear,
Sonwflake typo, Apex low-signal, fabricated name) reach the right final state; `kill -9` during a run
→ restart → INTERRUPTED → retry resumes at the next node.

**Not verified:** behaviour against the live Tavily and Gemini APIs. The dummy outputs are canned,
so draft quality, entity scores and real-world latency are unknown until keys are added.

## Setup

Needs Python 3.11+ and Node 20.19+.

```bash
cd backend
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env        # then fill in GEMINI_API_KEY and TAVILY_API_KEY
```

```bash
cd frontend
npm install
npm run build               # type-checks and builds the UI into frontend/dist
```

## Running

Real mode (needs `GEMINI_API_KEY` + `TAVILY_API_KEY` in `backend/.env`):

```bash
cd backend && .venv/bin/uvicorn app.main:app --port 8000     # API
cd frontend && npm run dev                                   # UI on http://localhost:5173 (proxies /api)
```

Or serve the built UI from the backend: `STATIC_DIR=../frontend/dist .venv/bin/uvicorn app.main:app`.

Dummy mode (no keys, no network; canned Tavily/Gemini/web, everything else is the real code):

```bash
cd backend && STATIC_DIR=../frontend/dist .venv/bin/python -m tests.dummy_server --port 8000
# open http://127.0.0.1:8000 ; DUMMY_DELAY=0.4 (default) slows nodes so streaming is visible
```

Optional `ACCESS_TOKEN` in `.env` locks `/api/*` (header `X-Access-Token`; set it in the UI via the key icon).

## Deploy for free (Plan A: Vercel + Render + Neon)

Why this split, and the alternatives: [`docs/Choices.md`](docs/Choices.md) (also `Choices.pdf`).
Everything below uses free plans and needs no card. About 20 minutes the first time.
Order matters: **keys → GitHub → Neon → Render → Vercel → back to Render for CORS.**

### Step 1: get the two API keys

- **Gemini:** go to <https://aistudio.google.com> → sign in → **Get API key** → **Create API key**
  (let it create a new project). Copy the key (starts with `AIza`).
  **Do not** turn on billing for that project. Without billing, the worst case is a quota error, never a charge.
- **Tavily:** go to <https://app.tavily.com> → sign up → the dashboard shows your key (starts with `tvly-`).
  The free plan gives 1,000 credits a month.

Keep both somewhere private (password manager). They only ever go into Render, never into git or Vercel.

### Step 2: push the code to GitHub

Render and Vercel deploy from GitHub. A **private** repo is fine. Create an empty repo on
github.com (no README, no .gitignore) called `signaltrace`, then from this folder:

```bash
git status                      # make sure NO .env file is listed
git add -A
git commit -m "SignalTrace: phases 0-6 + free deploy config"
git branch -M main
git remote add origin https://github.com/<your-username>/signaltrace.git
git push -u origin main
```

(If `gh` is installed and logged in: `gh repo create signaltrace --private --source . --push`.)

### Step 3: Neon (database)

<https://neon.tech> → sign up → **New project** → name `signaltrace`, Postgres version is up to you,
region **AWS US West (Oregon)** (same region as Render's default, so queries are fast).
On the dashboard click **Connect** and copy the connection string. It looks like
`postgresql://neondb_owner:...@ep-xxx.us-west-2.aws.neon.tech/neondb?sslmode=require`.
Paste it as-is later. The app converts it, and the tables are created automatically on first boot.

### Step 4: Render (backend)

<https://render.com> → sign up with GitHub → **New → Blueprint** → pick the `signaltrace` repo.
Render reads `render.yaml` (root `backend`, free plan, 1 worker, health check `/health`) and asks for:

| Variable | Value |
|---|---|
| `GEMINI_API_KEY` | from step 1 |
| `TAVILY_API_KEY` | from step 1 |
| `DATABASE_URL` | the Neon string from step 3 |
| `ACCESS_TOKEN` | any long random string, e.g. output of `openssl rand -hex 16`. This is the app's password. |
| `CORS_ORIGINS` | put `http://localhost:5173` for now; you replace it in step 6 |

Click **Apply**. The first build takes ~3-5 min. Then open
`https://signaltrace-api.onrender.com/health` (your exact URL is on the service page) → `{"status":"ok"}`.

### Step 5: Vercel (frontend)

<https://vercel.com> → sign up with GitHub → **Add New → Project** → import `signaltrace`.
- **Root Directory:** click *Edit* → choose `frontend`. The framework is detected as Vite; leave the build settings alone.
- **Environment Variables:** `VITE_API_BASE` = your Render URL, e.g. `https://signaltrace-api.onrender.com` (no `/api` at the end).
- **Deploy.** You get a URL like `https://signaltrace.vercel.app` (or `signaltrace-xyz.vercel.app`).

### Step 6: connect them (CORS)

Render → your service → **Environment** → set `CORS_ORIGINS` to the exact Vercel URL from step 5
(`https://...vercel.app`, no trailing slash) → **Save**. Render redeploys by itself (~1-2 min).
`CORS_ORIGIN_REGEX` in `render.yaml` already allows `https://signaltrace-*.vercel.app` preview URLs.
Edit it if your Vercel project has a different name.

### Step 7: use it

Open the Vercel URL → **key icon** (top right) → paste `ACCESS_TOKEN` → **Save** → pick a preset →
**Execute**. The first run after idle can take ~1 min while Render wakes up.

### Updating later

`git push` to `main` → Render and Vercel both redeploy automatically. Changing an env var on Vercel
needs a manual **Redeploy** (Deployments → ⋯ → Redeploy), because `VITE_API_BASE` is baked in at build time.

### If something is wrong

| What you see | Cause → fix |
|---|---|
| UI says *Missing or invalid access token* | Token not set or different → key icon, paste the exact `ACCESS_TOKEN` |
| Browser console: *blocked by CORS policy* | `CORS_ORIGINS` on Render doesn't exactly match the Vercel URL (https, no trailing `/`) |
| UI shows *Failed to fetch* / nothing loads | `VITE_API_BASE` wrong or Render asleep → open `/health` on Render, wait, reload; fix the variable + redeploy Vercel |
| Run **FAILED**: `GEMINI_API_KEY is not configured` | Key missing on Render → Environment → add it |
| Run **FAILED** with `429` / `RESOURCE_EXHAUSTED` | Gemini daily free quota used up → wait until midnight Pacific; then click **Retry** |
| Run **FAILED** at N2 with a Tavily error | Tavily credits used up (resets on the 1st) or key wrong |
| Run shows **INTERRUPTED** | Render restarted mid-run (sleep/redeploy) → click **Retry**, it resumes where it stopped |
| Render deploy fails at `pip install` | Check that `PYTHON_VERSION` is `3.11.11` in Render's Environment |

**Before recording the demo:** open `/health` a minute earlier so Render is awake. Free budget is about
200 runs a month (Tavily) and about 70 a day (Gemini).

## Tests

```bash
cd backend
.venv/bin/python -m pytest -v          # offline suite (fakes only for fault injection)
.venv/bin/python -m pytest -m live -v  # live checks; needs real keys in backend/.env
TEST_DATABASE_URL=postgresql://user@host/db .venv/bin/python -m pytest   # same suite on Postgres (drops tables!)
```

## Layout

```
backend/app/
  config.py            every SRS constant/threshold, named (0.35 / 0.65 / 0.22 / 0.01 / 180 …)
  database.py models.py SQLite (WAL) or Postgres/Neon via asyncpg; runs + telemetry_events (UNIQUE run_id+sequence_num)
  telemetry.py         redacting TelemetryEmitter + in-process pub/sub bus
  main.py              FastAPI app, lifespan reconciles orphaned runs -> INTERRUPTED
  tools/search.py      Tavily client, URL canonicalisation + dedup
  tools/scraper.py     SSRF-safe scraper (IP pinning, redirect re-validation, 512 KB cap, SPA fallback)
  tools/llm.py         Gemini structured outputs -> validated Pydantic instance + token counts
  agent/scoring.py     S_total formula, tie-break, three-way gate
  agent/prompts.py     <untrusted_web_evidence> fencing + system prompts
  agent/nodes.py       N1–N7
  agent/orchestrator.py checkpointed state machine, Semaphore(3), HITL resolve, retry/resume
  api/routes.py        REST + SSE (Last-Event-ID / ?after_seq replay, overflow fallback, end event)
backend/tests/         scoring, adapters, state machine, auditor, security, api, sse, resilience
backend/tests/dummy_providers.py, dummy_server.py   keyless providers + launcher (test/demo only)
frontend/src/          App.tsx, components/*, lib/useRunStream.ts (EventSource + dedupe watermark)
docs/TDR.md            approved decision record (assumption log)
```

## Notable decision

The SRS asks for forced `tool_choice`. LLM calls use the `google-genai` SDK's structured JSON
outputs (`response_mime_type="application/json"` with `response_json_schema`) and bounded
exponential backoff for `429`/`503` errors. See TDR F9.

## Next steps

1. Add keys to `backend/.env`, run `pytest -m live`, then a live Stripe run in the UI (Phase 4 live gate).
   Or deploy straight away (section above) and run the presets on the hosted URL.
2. Run the 5 presets live and tune prompts/scores if real Gemini output differs from the dummy shapes.
