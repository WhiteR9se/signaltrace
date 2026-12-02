"""Settings and the single source of truth for every scoring constant (SRS §2.1, TDR A5)."""
from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict

# ---- SRS §2.1 canonical constants ----
MIN_VIABLE_SCORE: float = 0.35
CONFIDENT_LOCK_SCORE: float = 0.65
DISAMBIGUATION_MARGIN: float = 0.22
TIE_BREAKER_DELTA: float = 0.01
STALE_SIGNAL_DAYS: int = 180

STANDARD_WEIGHTS = (0.30, 0.45, 0.25)  # name, desc, intent
SPARSE_WEIGHTS = (0.30, 0.15, 0.55)
SCORE_DECIMALS: int = 4

# ---- Other SRS thresholds, named (TDR A5) ----
SPARSE_DESCRIPTION_CHARS: int = 15
TYPO_SIMILARITY_MIN: float = 0.65
MAX_CANDIDATES: int = 4
TRACK_AB_MAX_RESULTS: int = 6
TRACK_C_MAX_RESULTS: int = 4
SPA_MIN_TEXT_CHARS: int = 150
HOMEPAGE_MAX_CHARS: int = 4500
SCRAPE_MAX_BYTES: int = 512_000
SCRAPE_CONNECT_TIMEOUT: float = 4.0
SCRAPE_READ_TIMEOUT: float = 6.0
MAX_REDIRECTS: int = 3
MAX_FALLBACK_SUBPAGES: int = 2
TAVILY_TIMEOUT: float = 10.0
TAVILY_RETRIES: int = 1
RANK_TIER_WEIGHT: float = 0.40
RANK_INTENT_WEIGHT: float = 0.60
TIER_WEIGHTS = {"TIER_1_EVENT": 1.0, "TIER_2_HIRING": 0.7, "TIER_3_POSITIONING": 0.4}  # TDR B5
EMAIL_MIN_WORDS: int = 90
EMAIL_MAX_WORDS: int = 135
LINKEDIN_MAX_CHARS: int = 280  # strictly less than
MAX_AUDIT_RETRIES: int = 1
MAX_CONCURRENT_RUNS: int = 3
MAX_PENDING_RUNS: int = 20
LLM_TIMEOUT: float = 60.0
LLM_MAX_RETRIES: int = 3
SSE_HEARTBEAT_SECONDS: float = 15.0
SUBSCRIBER_QUEUE_SIZE: int = 1000
RATE_LIMIT_PER_MINUTE: int = 10  # run creations per IP

RECOVERY_ERROR_REASON = "Server restarted during active execution"
GROUNDING_DISCLAIMER = (
    "Evidence alignment measures strict textual alignment between the draft and the retrieved "
    "external evidence (1.00 = zero extrapolation by the LLM). It does not certify the real-world "
    "truth of third-party sources."
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    GEMINI_API_KEY: str = ""
    TAVILY_API_KEY: str = ""
    GEMINI_MODEL: str = "gemini-3.5-flash-lite"
    DATABASE_URL: str = "sqlite+aiosqlite:///./data/signaltrace.db"
    ACCESS_TOKEN: str = ""
    CORS_ORIGINS: str = "http://localhost:5173,http://127.0.0.1:5173"
    CORS_ORIGIN_REGEX: str = ""  # e.g. https://signaltrace-[a-z0-9-]+\.vercel\.app for Vercel previews
    STATIC_DIR: str = ""  # set in the container to serve the built frontend

    @property
    def cors_origins(self) -> list[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
