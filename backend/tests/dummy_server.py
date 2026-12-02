"""Run the real FastAPI app with keyless dummy providers (no Tavily/Gemini/web traffic).

    cd backend && DUMMY_DELAY=0.4 .venv/bin/python -m tests.dummy_server --port 8000

Everything except the three external providers is the production code path: API, orchestrator,
checkpointing, SQLite, SSE, crash recovery. Use it for UI work and demos without keys.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--db", default="./data/dummy.db", help="SQLite file")
    ap.add_argument("--database-url", default=None, help="any DATABASE_URL, e.g. a Postgres/Neon URL")
    a = ap.parse_args()
    os.environ["DATABASE_URL"] = a.database_url or f"sqlite+aiosqlite:///{a.db}"
    os.environ.setdefault("DUMMY_DELAY", "0.4")

    import uvicorn

    from app.agent.orchestrator import Orchestrator, set_orchestrator
    from tests.dummy_providers import dummy_services

    set_orchestrator(Orchestrator(dummy_services()))
    from app.main import create_app

    uvicorn.run(create_app(), host=a.host, port=a.port, log_level="info")


if __name__ == "__main__":
    main()
