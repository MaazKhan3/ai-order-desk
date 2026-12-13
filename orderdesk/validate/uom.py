"""Deterministic UoM normalization and per-SKU conversion checks (PLAN.md §4d)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from orderdesk.validate.reasons import ReasonCode

ALIASES_PATH = Path(__file__).with_name("uom_aliases.yaml")


@lru_cache(maxsize=1)
def load_uom_config(path: Path = ALIASES_PATH) -> tuple[dict[str, str], set[str]]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    aliases = {str(k).strip().upper(): str(v).strip().upper() for k, v in (data.get("aliases") or {}).items()}
    ambiguous = {str(x).strip().upper() for x in (data.get("ambiguous") or [])}
    return aliases, ambiguous


@dataclass(frozen=True)
class UomResolution:
    canonical_uom: str | None
    final_uom: str | None
    final_qty: Decimal | None
    conversion_note: str | None = None
    reason: ReasonCode | None = None


def normalize_uom_token(raw_uom: str | None) -> str | None:
    if not raw_uom:
        return None
    cleaned = raw_uom.strip().upper().rstrip(".")
    return cleaned or None


def resolve_uom(
    raw_uom: str | None,
    qty: Decimal | None,
    catalog_item: dict[str, Any] | None = None,
) -> UomResolution:
    """Resolve and validate a line UoM against aliases and per-SKU sellable units/conversions.

    Catalog conversions convention:
        conversions maps source UoM -> {"to": target_uom, "factor": Decimal_multiplier}
        OR numeric factor meaning target_qty = qty * factor (e.g. EA -> CS with factor 1/12, or
        divisor via {"to": "CS", "divide_by": 12}).
        Also supports simple catalog `pack_qty` when SKU sells in CS/BX and PO orders EA!
    """
    aliases, ambiguous_set = load_uom_config()
    token = normalize_uom_token(raw_uom)

    if token is None:
        # Default to catalog sellable UoM if unambiguous and SKU matched, else leave None
        if catalog_item:
            sku_uom = normalize_uom_token(catalog_item.get("uom")) or "EA"
            return UomResolution(canonical_uom=sku_uom, final_uom=sku_uom, final_qty=qty)
        return UomResolution(canonical_uom=None, final_uom=None, final_qty=qty)

    sellable_uoms: list[str] = []
    if catalog_item:
        raw_sellable = catalog_item.get("sellable_uoms") or [catalog_item.get("uom") or "EA"]
        sellable_uoms = [normalize_uom_token(u) or "EA" for u in raw_sellable]

    # Ambiguous units (M, C): always red UNLESS catalog explicitly lists them as sellable
    if token in ambiguous_set:
        if token in sellable_uoms:
            return UomResolution(canonical_uom=token, final_uom=token, final_qty=qty)
        return UomResolution(
            canonical_uom=token,
            final_uom=token,
            final_qty=qty,
            reason=ReasonCode.UOM_AMBIGUOUS,
        )

    canonical = aliases.get(token)
    if canonical is None:
        if token in sellable_uoms:
            canonical = token
        else:
            return UomResolution(
                canonical_uom=None,
                final_uom=token,
                final_qty=qty,
                reason=ReasonCode.UOM_UNKNOWN,
            )

    # Without a matched catalog item, alias normalization succeeds
    if not catalog_item:
        return UomResolution(canonical_uom=canonical, final_uom=canonical, final_qty=qty)

    # Check if canonical UoM is directly sellable for this SKU
    if canonical in sellable_uoms:
        note = None
        if qty is not None and token != canonical:
            note = f"{qty.normalize()} {token} -> {qty.normalize()} {canonical}"
        return UomResolution(
            canonical_uom=canonical,
            final_uom=canonical,
            final_qty=qty,
            conversion_note=note,
        )

    # Try explicit conversion table on SKU
    conversions: dict[str, Any] = catalog_item.get("conversions") or {}
    sku_primary_uom = normalize_uom_token(catalog_item.get("uom")) or (sellable_uoms[0] if sellable_uoms else "EA")

    conv_entry = conversions.get(canonical) or conversions.get(token)
    target_uom: str | None = None
    converted_qty: Decimal | None = None

    if conv_entry is not None and qty is not None:
        if isinstance(conv_entry, dict):
            target_uom = normalize_uom_token(conv_entry.get("to")) or sku_primary_uom
            if "divide_by" in conv_entry:
                divisor = Decimal(str(conv_entry["divide_by"]))
                if divisor > 0:
                    converted_qty = qty / divisor
            elif "multiply_by" in conv_entry:
                mult = Decimal(str(conv_entry["multiply_by"]))
                converted_qty = qty * mult
            elif "factor" in conv_entry:
                converted_qty = qty * Decimal(str(conv_entry["factor"]))
        else:
            # Numeric factor directly maps canonical -> sku_primary_uom
            target_uom = sku_primary_uom
            converted_qty = qty * Decimal(str(conv_entry))
    elif canonical == "EA" and catalog_item.get("pack_qty") and sku_primary_uom in ("CS", "BX", "PK", "DZ"):
        # Standard fallback: SKU sold by CS/BX with pack_qty EA per case
        pack_qty = Decimal(str(catalog_item["pack_qty"]))
        if pack_qty > 0 and qty is not None:
            target_uom = sku_primary_uom
            converted_qty = qty / pack_qty

    if target_uom and target_uom in sellable_uoms and converted_qty is not None:
        # Check for fractional result (e.g. 30 EA -> 2.5 CS => UOM_FRACTIONAL)
        if converted_qty != converted_qty.to_integral_value():
            return UomResolution(
                canonical_uom=canonical,
                final_uom=target_uom,
                final_qty=converted_qty,
                conversion_note=f"{qty.normalize()} {canonical} -> {converted_qty.normalize()} {target_uom} (fractional)",
                reason=ReasonCode.UOM_FRACTIONAL,
            )
        int_qty = converted_qty.to_integral_value()
        return UomResolution(
            canonical_uom=canonical,
            final_uom=target_uom,
            final_qty=int_qty,
            conversion_note=f"{qty.normalize()} {canonical} -> {int_qty} {target_uom}",
        )

    return UomResolution(
        canonical_uom=canonical,
        final_uom=canonical,
        final_qty=qty,
        reason=ReasonCode.UOM_NOT_SELLABLE,
    )
