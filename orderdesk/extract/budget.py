"""Hard spend cap ($3.00 default) and free-tier data-policy guard backed by SQLite."""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP

from orderdesk.config import Settings
from orderdesk.db import Database, utc_now_iso

ONE_MILLION = Decimal("1000000")
MICRO_DOLLAR = Decimal("0.000001")


class SpendCapExceededError(RuntimeError):
    """Raised whenever an LLM call would breach the hard spend cap."""


class FreeTierPolicyError(RuntimeError):
    """Raised if real prospect data is routed to a free-tier LLM."""


class SpendGuard:
    """Enforces PLAN.md §3 spend guard and data policy atomically via SQLite."""

    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    def estimate_cost(self, model: str, input_tokens: int, output_tokens: int, tier: str = "paid") -> Decimal:
        """Compute exact Decimal USD cost from token counts and configured price table."""
        if tier == "free" or model.startswith("mock"):
            return Decimal("0.000000")
        in_price, out_price = self.settings.model_prices(model)
        in_cost = (Decimal(max(0, input_tokens)) * in_price) / ONE_MILLION
        out_cost = (Decimal(max(0, output_tokens)) * out_price) / ONE_MILLION
        return (in_cost + out_cost).quantize(MICRO_DOLLAR, rounding=ROUND_HALF_UP)

    def total_spent_usd(self) -> Decimal:
        conn = self.db.connect()
        try:
            rows = conn.execute("SELECT cost_usd FROM spend_log").fetchall()
            total = Decimal("0.000000")
            for row in rows:
                total += Decimal(row["cost_usd"])
            return total.quantize(MICRO_DOLLAR, rounding=ROUND_HALF_UP)
        finally:
            conn.close()

    def remaining_usd(self) -> Decimal:
        rem = self.settings.spend_cap_usd - self.total_spent_usd()
        return max(Decimal("0.000000"), rem.quantize(MICRO_DOLLAR, rounding=ROUND_HALF_UP))

    def enforce_data_policy(
        self,
        provider: str,
        tier: str,
        is_prospect_data: bool,
        base_url: str | None = None,
        api_key: str | None = None,
    ) -> None:
        """Enforce free-tier prospect data restrictions and ORDERDESK_STRICT_ZDR."""
        eff_base = (base_url if base_url is not None else self.settings.resolved_openai_base_url) or ""
        eff_key = (api_key if api_key is not None else (self.settings.openai_api_key or "")).strip()
        is_groq = "groq.com" in eff_base.lower() or eff_key.startswith("gsk_")

        if self.settings.strict_zdr:
            if provider == "mock":
                raise FreeTierPolicyError(
                    "STRICT_ZDR enabled: mock LLM provider is blocked. "
                    "Configure paid OpenAI ZDR (ORDERDESK_LLM_PROVIDER=openai with sk-... key)."
                )
            if provider == "gemini" and tier == "free":
                raise FreeTierPolicyError(
                    "STRICT_ZDR enabled: Gemini free tier is blocked. "
                    "Switch to paid OpenAI ZDR or ORDERDESK_GEMINI_TIER=paid."
                )
            if provider == "openai" and (is_groq or tier == "free"):
                raise FreeTierPolicyError(
                    "STRICT_ZDR enabled: Groq / free-tier OpenAI-compatible endpoint is blocked. "
                    "Provide a paid OpenAI API key (sk-...) with Zero Data Retention."
                )

        if is_prospect_data and provider == "gemini" and tier == "free":
            raise FreeTierPolicyError(
                "Refused to send real prospect PO data to Gemini free tier. "
                "Switch ORDERDESK_GEMINI_TIER=paid before processing prospect documents."
            )

    def check_can_spend(
        self,
        model: str,
        estimated_input_tokens: int = 2000,
        estimated_output_tokens: int = 1000,
        tier: str = "paid",
    ) -> Decimal:
        """Atomically verify remaining budget BEFORE issuing any paid API call."""
        est_cost = self.estimate_cost(model, estimated_input_tokens, estimated_output_tokens, tier=tier)
        if est_cost == Decimal("0.000000"):
            return est_cost

        with self.db.transaction(immediate=True) as conn:
            rows = conn.execute("SELECT cost_usd FROM spend_log").fetchall()
            spent = sum((Decimal(r["cost_usd"]) for r in rows), Decimal("0.000000"))
            cap = self.settings.spend_cap_usd
            if spent >= cap or (spent + est_cost) > cap:
                raise SpendCapExceededError(
                    f"Hard spend cap reached: spent=${spent:.6f}, "
                    f"estimated_call=${est_cost:.6f}, cap=${cap:.2f}."
                )
        return est_cost

    def record_usage(
        self,
        provider: str,
        model: str,
        tier: str,
        purpose: str,
        input_tokens: int,
        output_tokens: int,
        demo_slug: str | None = None,
        doc_hash: str | None = None,
    ) -> Decimal:
        """Log exact token usage and cost to SQLite."""
        cost = self.estimate_cost(model, input_tokens, output_tokens, tier=tier)
        with self.db.transaction(immediate=True) as conn:
            conn.execute(
                """
                INSERT INTO spend_log (
                    created_at, provider, model, tier, purpose,
                    input_tokens, output_tokens, cost_usd, demo_slug, doc_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    utc_now_iso(),
                    provider,
                    model,
                    tier,
                    purpose,
                    int(input_tokens),
                    int(output_tokens),
                    f"{cost:.6f}",
                    demo_slug,
                    doc_hash,
                ),
            )
        return cost
