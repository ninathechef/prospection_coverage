"""
fuzzy_match.py
Two-method matching logic for SellFi <-> KBO record linkage.

Method 1 (primary)   — component-based: street fuzzy (NL or FR) + house number exact match only
                       Score >= SCORE_AUTO (85) with exact house number → KBO_ACTIVE
                       Anything else → KBO_NOT_FOUND (no review queue)

Legacy helper best_address_match() is kept for the sub-check which searches
all KBO regardless of NACE to detect closures.
"""

from rapidfuzz import fuzz


# ---------------------------------------------------------------------------
# Thresholds
# ---------------------------------------------------------------------------

SCORE_AUTO   = 85   # street >= 85 + house number exact → auto-match (KBO_ACTIVE)

# Component method synthetic score for confirmed match
COMP_EXACT   = 95   # street >= 85 + house base exact

# House number tolerance — exact only (0), no near-match in this stage
HN_EXACT = 0

# NACE codes that are on-trade beer-relevant targets
TARGET_NACE = {
    '5630', '5610', '5611', '5612', '5629', '5621', '5622',
    '5510', '9311', '9312', '9319', '9329', '9200',
}


# ---------------------------------------------------------------------------
# Method 1 — Component-based matching (street fuzzy + exact house number)
# ---------------------------------------------------------------------------

def _parse_house_base(raw) -> int | None:
    """Parse house_number_base field from a KBO or SellFi dict (string or int)."""
    if raw is None or str(raw).strip() in ('', 'nan', 'None'):
        return None
    try:
        return int(str(raw).strip())
    except ValueError:
        return None


def best_component_match(
    sellfi_street_norm: str,
    sellfi_house_base: int | None,
    kbo_block: list[dict],
) -> dict | None:
    """
    Find the best KBO record using component-based matching.
    Only returns a match if:
      - Street fuzzy score (NL or FR) >= SCORE_AUTO (85)
      - House number is an exact match (diff == 0)
      - OR house number is missing on one side (ambiguous — caller decides)

    Returns None if no qualifying record found.
    """
    if not kbo_block:
        return None

    best = None
    best_score = -1.0

    for kbo_row in kbo_block:
        nl = str(kbo_row.get('street_name_nl_norm') or '')
        fr = str(kbo_row.get('street_name_fr_norm') or '')

        street_score = max(
            fuzz.token_sort_ratio(sellfi_street_norm, nl) if nl else 0,
            fuzz.token_sort_ratio(sellfi_street_norm, fr) if fr else 0,
        )

        if street_score < SCORE_AUTO:
            continue

        kbo_hn = _parse_house_base(kbo_row.get('house_number_base'))

        if sellfi_house_base is not None and kbo_hn is not None:
            if abs(sellfi_house_base - kbo_hn) != HN_EXACT:
                continue  # street matches but house number differs — not a match
            score = float(COMP_EXACT)
        else:
            # House number missing on one side — return as best candidate,
            # assign_kbo_tag will treat this as KBO_NOT_FOUND
            score = float(COMP_EXACT)

        if score > best_score:
            best_score = score
            best = {**kbo_row, 'match_score': score, 'match_method': 'component'}

    return best if best_score >= COMP_EXACT else None


# ---------------------------------------------------------------------------
# Legacy — full address_normalised fuzzy match
# Used by: sub-check (step3b), Stage 4 OSM matching
# ---------------------------------------------------------------------------

def address_score(addr1: str, addr2: str) -> float:
    return fuzz.token_sort_ratio(str(addr1), str(addr2))


def best_address_match(sellfi_addr: str, kbo_block: list[dict]) -> dict | None:
    """
    token_sort_ratio on full address_normalised string. Postcode-blocked.
    Returns the highest-scoring record, or None if block is empty.
    """
    if not kbo_block:
        return None

    best = None
    best_score = -1
    for kbo_row in kbo_block:
        score = address_score(sellfi_addr, kbo_row.get('address_normalised', ''))
        if score > best_score:
            best_score = score
            best = {**kbo_row, 'match_score': score, 'match_method': 'address'}

    return best


# ---------------------------------------------------------------------------
# Tag assignment
# ---------------------------------------------------------------------------

def assign_kbo_tag(match: dict | None, score: float, kbo_status: str) -> str:
    """
    Return pipeline tag based on match score, KBO record status, and NACE code.

    Score >= SCORE_AUTO (85) with exact house number:
      - stopped or struck-off  → KBO_INACTIVE
      - non-target NACE        → KBO_ACTIVE_WRONGNACE
      - target NACE, active    → KBO_ACTIVE
    Anything else → KBO_NOT_FOUND (caller runs sub-check)
    """
    if match is None or score < SCORE_AUTO:
        return 'KBO_NOT_FOUND'

    is_stopped = str(kbo_status).strip().lower() == 'stopped'
    _struck_raw = str(match.get('address_struck_off_date') or '').strip()
    is_struck_off = bool(_struck_raw) and _struck_raw.lower() != 'nan'

    if is_stopped or is_struck_off:
        return 'KBO_INACTIVE'

    nace4 = str(match.get('nace_code') or '')[:4]
    if nace4 and nace4 not in TARGET_NACE:
        return 'KBO_ACTIVE_WRONGNACE'

    return 'KBO_ACTIVE'
