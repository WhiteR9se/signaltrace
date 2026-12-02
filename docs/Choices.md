---
title: "SignalTrace: zero-cost deployment choices"
subtitle: "Which free services to use for the LLM, web search, backend, database and frontend"
date: "3 December 2026"
geometry: margin=2cm
fontsize: 10pt
colorlinks: true
---

# 1. Recommendation

| Piece | Pick | Free allowance (Dec 2026) | Card needed? |
|---|---|---|---|
| LLM | **Google Gemini API, `gemini-3.5-flash-lite`** (already wired in) | ~15 requests/min, ~500 requests/day (community-reported) | No |
| Web search | **Tavily** (already wired in) | 1,000 credits/month, resets on the 1st | No |
| Frontend | **Vercel** (Hobby plan, static Vite build) | Plenty for a demo | No |
| Backend | **Plan A: Render free web service** | 750 h/month, sleeps after 15 min idle | No |
| | **Plan B: Oracle Cloud Always Free VM** (the robust one) | Always-on ARM VM, ~2 OCPU / 12 GB after the 2026 cut | Yes, for identity check only |
| Database | Plan A: **Neon Postgres** free · Plan B: **SQLite on the VM disk** | Neon: 0.5 GB, 100 CU-hours/project | No |

**Short version.** Keep Gemini and Tavily as they are. If you don't want to give anyone a card,
go with **Vercel + Render + Neon**. It costs nothing, but the first request after idle is slow and
needs a small code change for Postgres. If you can put a card in for verification only (no
charges on Always Free), **Vercel + Oracle VM + Cloudflare Tunnel** is the sturdier setup: it never
sleeps, SQLite stays on disk, and the code runs unchanged.

**Tavily is the limit you will hit first, not Gemini.** At 5 credits per run you get about
**200 runs a month**, which is plenty for a case-study demo and the video.

# 2. What the backend needs from a host

This decides everything else, and it rules out a lot of "free backend" options:

1. **A long-lived process.** A run is an `asyncio` task that keeps going *after* `POST /api/runs`
   returns, for 10 to 60 seconds. Serverless functions (Vercel Functions, Lambda, Workers) freeze or
   kill work once the response is sent. **That is why Vercel can host only the frontend.**
2. **Long-held HTTP connections for SSE.** The telemetry stream stays open for the whole run.
   The host's proxy must not buffer it or cut it off quickly. The app already sends
   `X-Accel-Buffering: no` and a 15 s heartbeat.
3. **Exactly one instance.** The live event bus and the "max 3 concurrent runs" semaphore live in
   memory. Two instances would split the bus. On any platform with autoscaling, set
   **max instances = 1**.
4. **A database that survives restarts.** Run history, checkpoints (retry-from-node) and the
   telemetry replay all live in the DB. Free PaaS disks are usually wiped on every sleep or
   redeploy, so either the DB goes off-box (Neon) or the host needs a real disk (VM).

# 3. Free-quota budget for one run

Counted from the code (`app/agent/nodes.py`):

| Step | Tavily credits | Gemini calls |
|---|---|---|
| N1 typo check (skipped when description is empty) | 0 | 0 to 1 |
| N2 discovery, tracks A, B, C (`search_depth="basic"` = 1 credit each) | 2 to 3 | 0 |
| N3 candidate extraction | 0 | 1 |
| N4 signal mining, Tier 1 + Tier 2 | 2 | 0 |
| N5 signal extraction | 0 | 1 |
| N6 draft (+1 if the audit asks for a rewrite) | 0 | 1 to 2 |
| N7 claim audit (+1 after a rewrite) | 0 | 1 to 2 |
| **Total** | **about 5** | **4 to 7** |

* **Tavily:** 1,000 / 5 ≈ **200 runs a month**, or about 6 a day on average.
* **Gemini Flash-Lite:** 500 / 7 ≈ **70 runs a day**. At 15 requests/min, three runs at once can
  briefly hit a 429. The client already backs off and retries 3 times, so this shows up as a
  slower run, not a failure.
* **Don't switch to plain Gemini Flash** to "upgrade quality". Its free tier was reported at only
  ~20 requests/day, which is about 3 runs.

# 4. LLM: Google Gemini (keep it)

**Why it is the right free choice:** a real free quota with no card, structured JSON output
(what `app/tools/llm.py` relies on), and fast Flash-Lite latency. The code is already switched.

Things to know:

* **Limits are per Google Cloud project, not per key,** and reset at midnight Pacific time.
  The figures above come from developers reading their own AI Studio dashboards, not from Google,
  so open *AI Studio → Rate limits* for your project to see the real numbers.
* **Free-tier prompts can be used by Google to improve its products.** Google's Gemini API terms
  say so for unpaid quota (EU/UK/Swiss users get the paid-tier data terms). Company names and
  public web snippets are fine to send, but don't put private customer data through it.
* **Do not link a billing account to that project.** Once billing is linked, usage is charged.
  Keep the key in a project with no billing so it can only ever fail with a 429, never cost money.

# 5. Web search: Tavily (keep it), and the fallbacks

| Service | Free allowance | Card | Fit for SignalTrace |
|---|---|---|---|
| **Tavily** | 1,000 credits/month, recurring | No | **Best.** Already integrated, returns page content (`include_raw_content`), so fewer scrapes. |
| Exa | ~$10 of credits/month (≈2,500 basic searches) per Exa's blog | No (reported) | Good backup. Would need a new adapter in `tools/search.py`. |
| Serper (Google results) | 2,500 queries, **one-time** | No | Fine for a one-off demo, then it's gone. |
| Brave Search API | $5 credit/month | **Yes** | Not zero-friction any more. |
| SerpAPI | 250 searches/month | No | Too small. |
| SearXNG (self-hosted) | Unlimited | No | Only makes sense on the Oracle VM. Results are less consistent and it needs a new adapter. |

Tavily has a **"Student Account"** help page. As an IIIT Delhi student, check whether it gives
extra credits. I didn't confirm the amount.

If the 1,000 credits ever run out mid-month, the run fails cleanly at N2 with a `SEARCH_FAILED`
event. It won't silently produce a bad draft.

# 6. Backend hosting options compared

| Host | Free terms (Dec 2026) | Card | Verdict |
|---|---|---|---|
| **Render** (free web service) | 750 h/month, sleeps after 15 min idle, ~30-60 s cold start, **disk wiped on sleep/redeploy**, ~5 GB/month bandwidth | No | **Plan A.** Works if the DB lives on Neon. |
| **Oracle Cloud Always Free** (Ampere A1 VM) | Cut in mid-2026 to about 2 OCPU / 12 GB always-on, real persistent disk | Yes (verification) | **Plan B, the most robust.** Downsides: A1 capacity is often "out of stock" in popular regions, and you manage a Linux box. |
| Google Cloud Run | 2M requests + 240k vCPU-s/month free | Billing account | **Avoid for this app.** By default CPU is throttled once the response is sent, so the background run stalls. Fixing that means instance-based billing, which eats the free tier. |
| Railway | 30-day trial with $5, then **$1/month** of usage | No | Too small to stay up. |
| Fly.io | Free allowances ended Oct 2024, short trial only | Yes | Not free. |
| Koyeb | Reports conflict: no free compute for new users since Feb 2026, or a card hold | ? | Not reliable. |
| Hugging Face Spaces | Reports conflict on whether Docker Spaces are still free | ? | Not reliable. |

# 7. Database

| Option | Free terms | Use with |
|---|---|---|
| **SQLite file** (current code) | Free, zero setup | Oracle VM only, because the disk persists |
| **Neon Postgres** | 0.5 GB, 100 projects, 100 CU-hours/project, sleeps after 5 min, wakes in ~0.3 s, no time limit, no card | **Render** |
| Supabase Postgres | 500 MB, **pauses after 1 week idle** (manual resume) | Riskier for a demo you revisit rarely |
| Turso (libSQL) | 5 GB free, but reports disagree on scale-to-zero, and the async SQLAlchemy driver is less mature | Not worth the risk here |
| Render Postgres (free) | **Expires after 30 days** | No |

0.5 GB on Neon is enough for a demo. Each run stores raw search text plus telemetry, roughly 50 to 300 KB, so it still fits well over a thousand runs.

# 8. Plan A: Vercel + Render + Neon (no card anywhere)

1. **Neon:** create a project and copy the connection string.
2. **Code changes: done (3 Dec 2026).** Postgres via `asyncpg`, SQLite pragmas only on SQLite,
   connection pool that survives Neon's sleep (tested by restarting Postgres under the live server),
   DB password redacted from telemetry, `render.yaml` Blueprint, CORS for Vercel previews, root
   `.gitignore`. All 134 tests pass on SQLite and on a real Postgres 16. Step-by-step deploy steps
   are in the README, section "Deploy for free".
3. **Render:** New → Blueprint from the repo (reads `render.yaml`: root `backend`, free plan, 1 worker). Env vars:
   `GEMINI_API_KEY`, `TAVILY_API_KEY`, `DATABASE_URL`, `ACCESS_TOKEN`,
   `CORS_ORIGINS=https://<your-app>.vercel.app`.
4. **Vercel:** import the repo with root `frontend`, framework Vite, env
   `VITE_API_BASE=https://<your-service>.onrender.com`. The client already reads `VITE_API_BASE`.
5. **Cold starts:** the first visit after 15 idle minutes waits ~30-60 s. Before the demo or
   recording, open `/health` once. Or set a free cron pinger (e.g. cron-job.org) to hit `/health`
   every 10 minutes during the days you need it. One service running 24/7 uses ~720 of the 750 free
   hours.
6. **Side effect to know:** if Render restarts during a run, the run is marked `INTERRUPTED` on
   boot and you click *Retry*. That is the crash-recovery path working as designed.

# 9. Plan B: Vercel + Oracle VM + Cloudflare Tunnel (most robust)

1. Sign up for Oracle Cloud (card for verification). Create an **Ampere A1** Ubuntu VM within the
   Always Free shape. If it says "out of capacity", try another availability domain or retry later.
2. `git clone`, create the venv, `pip install -r requirements.txt`, put keys in `backend/.env`.
3. Run uvicorn under **systemd** (`Restart=always`, `--workers 1`). SQLite stays in
   `backend/data/` and survives reboots. **No code changes.**
4. HTTPS without opening ports: install **Cloudflare Tunnel** (`cloudflared`). It gives a free
   `*.trycloudflare.com` URL, or a stable one on any domain you add to Cloudflare. Alternative:
   a free DuckDNS name + Caddy for automatic HTTPS.
5. Vercel as in Plan A, pointing `VITE_API_BASE` at the tunnel URL. Or skip Vercel entirely: the
   backend already serves the built UI with `STATIC_DIR=../frontend/dist`.
6. Oracle has reclaimed **idle** Always Free VMs in the past. A real app with occasional traffic is
   usually fine. Keep the instance inside the free shape so nothing becomes billable.

# 10. Protect the free quotas once it is public

A public URL means anyone can burn your 1,000 Tavily credits. The app already has the tools:

* **Set `ACCESS_TOKEN`.** All `/api/*` then require it, and the UI has a key icon to enter it.
  Give it only to the reviewers.
* **Built-in limits:** 10 runs/min per IP, max 20 pending runs, 3 concurrent.
* **Keep both API keys only in the backend host's env vars, never in Vercel.** Nothing in the
  frontend needs them.

# 11. When would it start costing money?

| Trigger | What happens | Cheapest fix |
|---|---|---|
| > ~200 runs in a month | Tavily returns errors, runs fail at N2 | Wait for the 1st, add Exa as a fallback, or Tavily PAYG at $0.008/credit |
| > ~70 runs in a day | Gemini 429s, runs fail after retries | Wait until midnight PT; a second project only if the terms allow it |
| Render bandwidth > ~5 GB/month | Render bills or suspends | Not realistic for this app (pages are small) |
| Oracle A1 capacity unavailable | Can't create the VM | Use Plan A |

For a case-study demo, none of these should happen.

# 12. Sources and caveats

Free tiers change often, and several figures here come from third-party blogs rather than official
pages. They were checked on **3 Dec 2026**. Check each provider's own pricing page before relying
on a number.

* Gemini limits: [aifreeapi.com: free tier](https://www.aifreeapi.com/en/posts/google-gemini-api-free-tier),
  [aifreeapi.com: limits per tier](https://www.aifreeapi.com/en/posts/gemini-api-rate-limits-per-tier),
  [imisofts.com](https://imisofts.com/blog/gemini-api-free-tier-limits/),
  [scriptbyai.com](https://www.scriptbyai.com/gemini-api-free-tier-limits/)
* Gemini data use: [Gemini API terms](https://ai.google.dev/terms),
  [logs policy](https://ai.google.dev/gemini-api/docs/logs-policy)
* Tavily: [API credits docs](https://docs.tavily.com/documentation/api-credits),
  [pricing](https://www.tavily.com/pricing),
  [student account](https://help.tavily.com/articles/6606514713-student-account)
* Search alternatives: [Exa blog](https://exa.ai/blog/best-free-web-search-apis),
  [Firecrawl blog](https://www.firecrawl.dev/blog/best-free-web-search-apis),
  [cloro.dev on Brave](https://cloro.dev/comparisons/brave-search-api-alternatives/)
* Hosting: [snapdeploy.dev](https://snapdeploy.dev/state-of-free-hosting),
  [gregale.dev](https://gregale.dev/articles/free-backend-hosting-tiers-compared),
  [DEV: real limits](https://dev.to/octave_nkurunziza_afb0512/free-tier-hosting-for-side-projects-in-2026-real-limits-6ab),
  [Railway free plan](https://docs.railway.com/pricing/free-plan),
  [Cloud Run pricing](https://cloud.google.com/run/pricing)
* Oracle: [Always Free resources](https://docs.oracle.com/iaas/Content/FreeTier/resourceref.htm),
  [InfoQ on the 2026 cut](https://infoq.com/news/2026/07/oracle-cloud-free-tier-limits/)
* Databases: [Neon vs Supabase free plan](https://neon.com/guides/neon-vs-supabase-free-plan),
  [pkgpulse: Neon vs Supabase vs Turso](https://www.pkgpulse.com/guides/neon-vs-supabase-vs-turso-2026)
