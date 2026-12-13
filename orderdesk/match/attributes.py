"""Tier 3 deterministic attribute extractor and conflict gate (PLAN.md §5)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

# Color synonym map
COLOR_SYNONYMS: dict[str, str] = {
    "blue": "blue",
    "blu": "blue",
    "cobalt": "blue",
    "navy": "blue",
    "royal": "blue",
    "black": "black",
    "blk": "black",
    "white": "white",
    "wht": "white",
    "clear": "clear",
    "clr": "clear",
    "transparent": "clear",
    "green": "green",
    "grn": "green",
    "red": "red",
    "crimson": "red",
    "yellow": "yellow",
    "ylw": "yellow",
    "orange": "orange",
    "org": "orange",
    "gray": "gray",
    "grey": "gray",
    "gry": "gray",
    "silver": "gray",
    "brown": "brown",
    "brn": "brown",
    "tan": "brown",
    "purple": "purple",
    "prp": "purple",
    "violet": "purple",
    "pink": "pink",
    "pnk": "pink",
}

MATERIAL_SYNONYMS: dict[str, str] = {
    "nitrile": "nitrile",
    "vinyl": "vinyl",
    "latex": "latex",
    "poly": "poly",
    "polyethylene": "poly",
    "lldpe": "poly",
    "hdpe": "poly",
    "ldpe": "poly",
    "polypropylene": "polypropylene",
    "kraft": "kraft",
    "corrugated": "corrugated",
    "foam": "foam",
    "styrofoam": "foam",
    "paper": "paper",
    "aluminum": "aluminum",
    "aluminium": "aluminum",
    "foil": "aluminum",
    "stainless": "stainless",
    "steel": "steel",
    "cotton": "cotton",
    "microfiber": "microfiber",
    "bubble": "bubble",
    "acrylic": "acrylic",
    "rubber": "rubber",
    "bleach": "bleach",
}

SIZE_MAP: dict[str, str] = {
    "xxs": "XXS",
    "xs": "XS",
    "x-small": "XS",
    "extra small": "XS",
    "small": "S",
    "sm": "S",
    "s": "S",
    "medium": "M",
    "med": "M",
    "m": "M",
    "large": "L",
    "lg": "L",
    "lrg": "L",
    "l": "L",
    "xl": "XL",
    "x-large": "XL",
    "xlarge": "XL",
    "extra large": "XL",
    "2xl": "2XL",
    "xxl": "2XL",
    "xx-large": "2XL",
    "3xl": "3XL",
    "xxxl": "3XL",
    "xxx-large": "3XL",
}

# Patterns
_WORD_SIZE_RE = re.compile(
    r"\b(extra\s+small|x-small|xx-large|xxx-large|extra\s+large|x-large|xlarge|"
    r"small|medium|large|xxxl|3xl|xxl|2xl|xxs|xs|xl|sm|med|lg|lrg)\b",
    re.IGNORECASE,
)
# Standalone single-letter size S/M/L only when NOT preceded by a number (avoids "2 L", "100 M")
# and NOT followed by "/" or unit indicator
_SINGLE_SIZE_RE = re.compile(
    r"(?:^|[\s,(/-])(?:size\s+|sz\.?\s+)?(S|M|L)(?=$|[\s,)/-])",
)
# Context-sensitive lowercase single-letter size after glove/apparel keywords or comma
_CONTEXT_SINGLE_SIZE_RE = re.compile(
    r"(?:gloves?|nitrile|vinyl|latex|apron|coverall|coat|vest|size|sz)\b[^,\n]{0,20}?\b(s|m|l)\b",
    re.IGNORECASE,
)

# Thickness: mil or gauge (80 ga == 0.8 mil)
_MIL_RE = re.compile(r"\b(\d+(?:\.\d+)?)\s*-?\s*mil\b", re.IGNORECASE)
_GAUGE_RE = re.compile(r"\b(\d+(?:\.\d+)?)\s*-?\s*(?:ga|gauge)\b", re.IGNORECASE)

# Dimensions: 18" x 1500', 18in, 457mm, 24x36, 12 x 12 x 12
_DIM_SINGLE_RE = re.compile(
    r"\b(\d+(?:\.\d+)?)\s*(?:(\"|in\b|inch(?:es)?\b|mm\b|cm\b|ft\b|'))",
    re.IGNORECASE,
)
_DIM_MULTI_RE = re.compile(
    r"\b(\d+(?:\.\d+)?)\s*(?:\"|in)?\s*[xX×]\s*(\d+(?:\.\d+)?)(?:\s*(?:\"|in|ft|')?\s*[xX×]\s*(\d+(?:\.\d+)?))?\s*(?:\"|in|ft|'|mm|cm)?\b"
)

# Pack count: 100/bx, 1000/cs, case of 12, pk/50, 100ct, 100-pack
_PACK_RE_LIST = [
    re.compile(r"\b(\d+)\s*/\s*(?:cs|case|ctn|carton|bx|box|pk|pack|pkg|bg|bag|rl|roll|ea)\b", re.IGNORECASE),
    re.compile(r"\b(?:case|box|pack|pkg|carton|bag)\s+of\s+(\d+)\b", re.IGNORECASE),
    re.compile(r"\b(?:pk|pack|bx|cs)\s*/\s*(\d+)\b", re.IGNORECASE),
    re.compile(r"\b(\d+)\s*(?:-?\s*pack|-?\s*ct\b|\s*count\b|\s*per\s+(?:case|box|pack))\b", re.IGNORECASE),
]

# Capacity: oz, fl oz, gal, L, mL, qt
_CAPACITY_RE = re.compile(
    r"\b(\d+(?:\.\d+)?)\s*-?\s*(fl\.?\s*oz|oz|gal(?:lon)?s?|ml|liters?|litres?|l|qt|quarts?)\b",
    re.IGNORECASE,
)


def _to_inches(val: float, unit: str) -> float:
    u = unit.lower().strip()
    if u in ('"', "in", "inch", "inches"):
        return round(val, 2)
    if u == "mm":
        return round(val / 25.4, 2)
    if u == "cm":
        return round(val / 2.54, 2)
    if u in ("ft", "'"):
        return round(val * 12.0, 2)
    return round(val, 2)


def _to_fl_oz(val: float, unit: str) -> float:
    u = unit.lower().replace(".", "").strip()
    if "oz" in u:
        return round(val, 2)
    if u.startswith("gal"):
        return round(val * 128.0, 2)
    if u.startswith("qt") or u.startswith("quart"):
        return round(val * 32.0, 2)
    if u == "ml":
        return round(val / 29.5735, 2)
    if u in ("l", "liter", "liters", "litre", "litres"):
        return round(val * 33.814, 2)
    return round(val, 2)


def extract_attributes(text: str | None) -> dict[str, Any]:
    """Deterministically extract structured attributes from a PO line or catalog description."""
    if not text:
        return {}
    s = str(text)
    s_lower = s.lower()
    attrs: dict[str, Any] = {}

    # 1. Size
    m_size = _WORD_SIZE_RE.search(s)
    if m_size:
        token = re.sub(r"\s+", " ", m_size.group(1).lower()).strip()
        attrs["size"] = SIZE_MAP[token]
    else:
        # Check single uppercase S/M/L not preceded by digit
        for m in _SINGLE_SIZE_RE.finditer(s):
            start = m.start(1)
            before = s[:start].rstrip()
            if before and before[-1].isdigit():
                continue  # skip "2 L" or "100 M"
            # Avoid matching "M" at end if preceded by UoM context like "qty 50 M"
            tok = m.group(1).upper()
            if tok == "M" and re.search(r"\b\d+\s*$", before):
                continue
            attrs["size"] = tok
            break
        if "size" not in attrs:
            m_ctx = _CONTEXT_SINGLE_SIZE_RE.search(s)
            if m_ctx:
                attrs["size"] = m_ctx.group(1).upper()

    # 2. Color
    for word, canon in COLOR_SYNONYMS.items():
        if re.search(rf"\b{re.escape(word)}\b", s_lower):
            attrs["color"] = canon
            break

    # 3. Material
    for word, canon in MATERIAL_SYNONYMS.items():
        if re.search(rf"\b{re.escape(word)}\b", s_lower):
            attrs["material"] = canon
            break

    # 4. Thickness (normalized to mil)
    m_mil = _MIL_RE.search(s)
    if m_mil:
        attrs["thickness_mil"] = round(float(m_mil.group(1)), 3)
    else:
        m_ga = _GAUGE_RE.search(s)
        if m_ga:
            # 100 gauge == 1 mil
            attrs["thickness_mil"] = round(float(m_ga.group(1)) / 100.0, 3)

    # 5. Pack count
    for pat in _PACK_RE_LIST:
        m_pk = pat.search(s)
        if m_pk:
            attrs["pack_count"] = int(m_pk.group(1))
            break

    # 6. Capacity (normalized to fl oz)
    m_cap = _CAPACITY_RE.search(s)
    if m_cap:
        val = float(m_cap.group(1))
        unit = m_cap.group(2)
        # Skip single "l" if immediately preceded by size/glove context with no space? No, _CAPACITY_RE requires digit!
        attrs["capacity_oz"] = _to_fl_oz(val, unit)

    # 7. Dimensions (width/primary dim in inches + multi-dim tuple)
    dim_matches = _DIM_SINGLE_RE.findall(s)
    if dim_matches:
        in_vals = sorted({_to_inches(float(v), u) for v, u in dim_matches})
        # Primary linear dimension (first mentioned in inches)
        first_v, first_u = dim_matches[0]
        attrs["dim_in"] = _to_inches(float(first_v), first_u)
        if len(in_vals) > 1:
            attrs["dims_in"] = in_vals
    else:
        m_multi = _DIM_MULTI_RE.search(s)
        if m_multi:
            parts = [float(m_multi.group(1)), float(m_multi.group(2))]
            if m_multi.group(3):
                parts.append(float(m_multi.group(3)))
            attrs["dim_in"] = round(parts[0], 2)
            attrs["dims_in"] = sorted(round(p, 2) for p in parts)

    return attrs


@dataclass
class AttributeComparison:
    matched: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    missing_on_candidate: list[str] = field(default_factory=list)
    po_attr_count: int = 0

    @property
    def why_chips(self) -> list[str]:
        chips: list[str] = []
        for m in self.matched:
            chips.append(f"✓ {m}")
        for c in self.conflicts:
            chips.append(f"✗ {c}")
        for miss in self.missing_on_candidate:
            chips.append(f"? {miss}")
        return chips


def _approx_equal(a: float, b: float, rel_tol: float = 0.03) -> bool:
    if a == b:
        return True
    denom = max(abs(a), abs(b), 1e-6)
    return abs(a - b) / denom <= rel_tol


def compare_attributes(po_attrs: dict[str, Any], cat_attrs: dict[str, Any]) -> AttributeComparison:
    """Compare extracted attributes between PO line and catalog SKU.
    Any explicit conflict removes candidate from FUZZY_STRICT green eligibility.
    """
    comp = AttributeComparison(po_attr_count=len([k for k in po_attrs if k != "dims_in"]))

    for key, po_val in po_attrs.items():
        if key == "dims_in":
            continue
        if key not in cat_attrs or cat_attrs[key] is None:
            comp.missing_on_candidate.append(f"{key}:{po_val} unknown")
            continue

        cat_val = cat_attrs[key]
        if key in ("dim_in", "thickness_mil", "capacity_oz"):
            if _approx_equal(float(po_val), float(cat_val), rel_tol=0.03):
                comp.matched.append(f"{key}:{po_val}")
            else:
                # For dim_in, also check if po_val appears in candidate's dims_in list
                if key == "dim_in" and "dims_in" in cat_attrs and any(
                    _approx_equal(float(po_val), float(d), rel_tol=0.03) for d in cat_attrs["dims_in"]
                ):
                    comp.matched.append(f"{key}:{po_val}")
                else:
                    comp.conflicts.append(f"{key} {po_val}≠{cat_val}")
        elif key == "pack_count":
            if int(po_val) == int(cat_val):
                comp.matched.append(f"pack:{po_val}")
            else:
                comp.conflicts.append(f"pack {po_val}≠{cat_val}")
        else:
            if str(po_val).lower() == str(cat_val).lower():
                comp.matched.append(f"{po_val}")
            else:
                comp.conflicts.append(f"{key} {po_val}≠{cat_val}")

    return comp
