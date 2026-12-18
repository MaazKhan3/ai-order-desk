"""Central configuration, thresholds, model pricing table, and hard spend cap."""

from __future__ import annotations

from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# Price table: USD per 1,000,000 tokens (input_price, output_price)
DEFAULT_MODEL_PRICING_PER_1M: dict[str, tuple[Decimal, Decimal]] = {
    # Google Gemini (Dec 2026 secondary/verified benchmarks)
    "gemini-3.5-flash-lite": (Decimal("0.30"), Decimal("2.50")),
    "gemini-3.1-flash-lite": (Decimal("0.25"), Decimal("1.50")),
    "gemini-2.5-flash-lite": (Decimal("0.10"), Decimal("0.40")),
    "gemini-2.5-flash": (Decimal("0.30"), Decimal("2.50")),
    "gemini-2.0-flash-lite": (Decimal("0.075"), Decimal("0.30")),
    "gemini-2.0-flash": (Decimal("0.10"), Decimal("0.40")),
    # OpenAI fallback (verified live Dec 2026)
    "gpt-6-luna": (Decimal("0.10"), Decimal("0.50")),
    "gpt-5.4-mini": (Decimal("0.75"), Decimal("4.50")),
    "gpt-4o-mini": (Decimal("0.15"), Decimal("0.60")),
    # Groq OpenAI-compatible models (Dec 2026)
    "openai/gpt-oss-20b": (Decimal("0.075"), Decimal("0.30")),
    "openai/gpt-oss-120b": (Decimal("0.15"), Decimal("0.60")),
    "qwen/qwen3.8-27b": (Decimal("0.29"), Decimal("0.59")),
    # Local offline mock/deterministic extractor
    "mock-flash-lite": (Decimal("0.00"), Decimal("0.00")),
    "mock-flash": (Decimal("0.00"), Decimal("0.00")),
}


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables (prefix ORDERDESK_) or .env."""

    model_config = SettingsConfigDict(
        env_prefix="ORDERDESK_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Paths
    data_dir: Path = Field(default=Path("data"))
    db_filename: str = Field(default="orderdesk.db")

    # Market defaults (Locked Decision #5: US first, UK supported via CLI/toggle)
    default_locale: Literal["US", "UK"] = "US"
    default_currency: Literal["USD", "GBP"] = "USD"

    # LLM provider & models
    llm_provider: Literal["gemini", "openai", "mock"] = "mock"
    gemini_api_key: str | None = None
    gemini_tier: Literal["free", "paid"] = "free"
    primary_model: str = "gemini-2.5-flash-lite"
    escalation_model: str = "gemini-2.5-flash"

    openai_api_key: str | None = None
    openai_base_url: str | None = None
    openai_primary_model: str = "gpt-6-luna"
    openai_escalation_model: str = "gpt-5.4-mini"
    openai_vision_model: str | None = None

    prompt_version: str = "v1.0"

    # Hard spend guard ($3.00 default cap for all of Stage 1)
    spend_cap_usd: Decimal = Decimal("3.00")

    # Deterministic validation thresholds
    math_tolerance_usd: Decimal = Decimal("0.01")
    price_deviation_pct: Decimal = Decimal("0.10")  # >10% flags PRICE_DEVIATION
    max_future_ship_days: int = 365

    # Tier 4 SKU matching thresholds + kill switch (Locked Decision #2)
    fuzzy_auto_accept: bool = True
    fuzzy_min_score: float = 0.85
    fuzzy_min_margin: float = 0.15
    fuzzy_min_attr_matches: int = 2
    fuzzy_min_retriever_agreement: int = 2
    rrf_k: int = 60

    # Embedding model (lazy-loaded ONNX CPU — Locked Decision #4)
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    enable_semantic_embeddings: bool = True

    # OCR
    tesseract_cmd: str | None = None
    ocr_render_dpi: int = 200

    # Input limits & rate limiting (PLAN.md §2)
    max_upload_bytes: int = 10 * 1024 * 1024  # 10 MB
    max_pages: int = 10
    max_lines: int = 200
    rate_limit_ip_per_hour: int = 10
    rate_limit_demo_per_day: int = 50
    enforce_rate_limits: bool = True

    # Data hygiene & contact / ZDR policy
    ttl_hours: int = 24
    admin_password: str = "changeme"
    contact_email: str = ""
    strict_zdr: bool = False

    @property
    def db_path(self) -> Path:
        return self.data_dir / self.db_filename

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def demos_dir(self) -> Path:
        return self.data_dir / "demos"

    @property
    def resolved_openai_base_url(self) -> str | None:
        """Return explicit openai_base_url, or default to Groq when key starts with gsk_."""
        if self.openai_base_url and self.openai_base_url.strip():
            return self.openai_base_url.strip()
        if self.openai_api_key and self.openai_api_key.strip().startswith("gsk_"):
            return "https://api.groq.com/openai/v1"
        return None

    @property
    def resolved_openai_vision_model(self) -> str | None:
        """Return explicit vision model, or default Groq vision model when using Groq."""
        if self.openai_vision_model and self.openai_vision_model.strip():
            return self.openai_vision_model.strip()
        base = self.resolved_openai_base_url or ""
        if "groq.com" in base.lower():
            return "qwen/qwen3.8-27b"
        return None

    def model_prices(self, model: str) -> tuple[Decimal, Decimal]:
        """Return (input_per_1m_usd, output_per_1m_usd) for a model, defaulting conservatively."""
        if model in DEFAULT_MODEL_PRICING_PER_1M:
            return DEFAULT_MODEL_PRICING_PER_1M[model]
        # Conservative fallback pricing if an unknown paid model name is configured
        return (Decimal("0.50"), Decimal("3.00"))


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
