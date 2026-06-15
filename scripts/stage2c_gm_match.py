"""
stage2c_gm_match.py
Match source records against Google Places raw results, mirroring the
two-method matching logic of stage1_kbo_match.py exactly.

Method 1 (primary) — Component: street fuzzy >= 85 + house number exact match
    Same as best_component_match() in fuzzy_match.py.
    SellFi/KBO side: street_normalised / street_name_nl_norm + house_number_base
    Places side:     street extracted from gm_formatted_address (before first comma)
                     normalised with normalise_street(), house base with house_number_base()

Method 2 (fallback) — Full address token_sort_ratio >= 85
    Same as best_address_match() / step_subcheck() in fuzzy_match.py.
    Compares source address_normalised vs normalise_address(street, hn, postcode)
    built from the Places result.

No name fuzzy, no proximity — mirrors stage1 exactly.

Output renames sellfi_kbo_combined_tag -> sellfi_kbo_gm_combined_tag and
appends the GM result suffix to its value:
    SELLFI_ACTIVE_KBO_ACTIVE          -> SELLFI_ACTIVE_KBO_ACTIVE_GM_ACTIVE
    SELLFI_NOTFOUND_KBO_ACTIVE        -> SELLFI_NOTFOUND_KBO_ACTIVE_GM_NOTFOUND
    (etc.)

Inputs:  data/processed/stage1_kbo_matched.csv
         data/processed/stage1_kbo_prospects.csv
         data/processed/gm_places_raw_matched.csv
         data/processed/gm_places_raw_prospects.csv
Outputs: data/processed/stage2c_gm_matched.csv
         data/processed/stage2c_gm_prospects.csv
Cost:    Free
"""

import re
import sys
import pandas as pd
from pathlib import Path
from tqdm import tqdm
from rapidfuzz import fuzz

sys.path.insert(0, str(Path(__file__).resolve().parent))
from utils.normalise import normalise_address, normalise_street, house_number_base

ROOT = Path(__file__).resolve().parent.parent

MATCHED_PATH   = ROOT / 'data' / 'processed' / 'stage1_kbo_matched.csv'
PROSPECTS_PATH = ROOT / 'data' / 'processed' / 'stage1_kbo_prospects.csv'
RAW_MATCHED    = ROOT / 'data' / 'processed' / 'gm_places_raw_matched.csv'
RAW_PROSPECTS  = ROOT / 'data' / 'processed' / 'gm_places_raw_prospects.csv'
OUT_MATCHED    = ROOT / 'data' / 'processed' / 'stage2c_gm_matched.csv'
OUT_PROSPECTS  = ROOT / 'data' / 'processed' / 'stage2c_gm_prospects.csv'

# Mirrors fuzzy_match.py thresholds exactly
SCORE_AUTO = 85

SKIP_TAGS = {'EXTRATERRITORIAL_ACTIVE'}

# GM result tag suffix appended to sellfi_kbo_gm_combined_tag
PLACES_STATUS_MAP = {
    'OPERATIONAL':        'GM_ACTIVE',
    'CLOSED_PERMANENTLY': 'GM_INACTIVE',
    'CLOSED_TEMPORARILY': 'GM_TEMPCLOSED',
}
GM_NOTFOUND_SUFFIX = 'GM_NOTFOUND'

# Regex to split "Street Name 5A" -> ("Street Name", "5A")
_HN_AT_END = re.compile(r'^(.*?)\s+(\d+\S*)$')


# ---------------------------------------------------------------------------
# Places address parser
# ---------------------------------------------------------------------------

def split_places_address(formatted_address: str) -> tuple[str, str]:
    """
    Extract (street_name, house_number) from a Places formattedAddress.
    Places format for Belgium: "Nationalestraat 5, 2000 Antwerpen, Belgium"
    Takes the segment before the first comma, then splits off the trailing
    house number token.
    """
    segment = formatted_address.split(',')[0].strip()
    m = _HN_AT_END.match(segment)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return segment, ''   # no house number found


# ---------------------------------------------------------------------------
# Index builder
# ---------------------------------------------------------------------------

def build_pc_index(raw_df: pd.DataFrame) -> dict[str, list[dict]]:
    """
    Build postcode-blocked index from Places raw results.
    Pre-computes normalised street, house_number_base, and full address_normalised
    on the Places side so matching mirrors stage1 exactly.
    """
    index: dict[str, list[dict]] = {}
    for rec in raw_df.to_dict('records'):
        pc = str(rec.get('gm_postcode', '')).strip().zfill(4)
        if not pc or pc == '0000':
            continue

        street_raw, hn_raw = split_places_address(
            str(rec.get('gm_formatted_address', ''))
        )
        rec['gm_street_norm']       = normalise_street(street_raw)
        rec['gm_house_base']        = house_number_base(hn_raw)
        rec['gm_address_normalised'] = normalise_address(street_raw, hn_raw, pc)

        index.setdefault(pc, []).append(rec)
    return index


# ---------------------------------------------------------------------------
# Method 1 — Component: street fuzzy >= 85 + exact house number
# Mirrors best_component_match() in fuzzy_match.py
# ---------------------------------------------------------------------------

def method1_component(src_street_norm: str, src_hn_base: int | None,
                      pc: str, pc_index: dict) -> dict | None:
    best, best_score = None, -1.0
    for place in pc_index.get(pc, []):
        gm_street = place.get('gm_street_norm', '')
        if not gm_street:
            continue
        score = fuzz.token_sort_ratio(src_street_norm, gm_street)
        if score < SCORE_AUTO:
            continue
        gm_hn = place.get('gm_house_base')
        if src_hn_base is not None and gm_hn is not None:
            if src_hn_base != gm_hn:
                continue   # street matches but house number differs
        if score > best_score:
            best_score, best = score, place

    if best is not None:
        return {**best, 'gm_match_method': 'component', 'gm_match_score': best_score}
    return None


# ---------------------------------------------------------------------------
# Method 2 — Full address token_sort_ratio >= 85
# Mirrors best_address_match() / step_subcheck() in fuzzy_match.py
# ---------------------------------------------------------------------------

def method2_address(src_addr_norm: str, pc: str,
                    pc_index: dict) -> dict | None:
    best, best_score = None, -1.0
    for place in pc_index.get(pc, []):
        gm_addr = place.get('gm_address_normalised', '')
        if not gm_addr:
            continue
        score = fuzz.token_sort_ratio(src_addr_norm, gm_addr)
        if score > best_score:
            best_score, best = score, place

    if best is not None and best_score >= SCORE_AUTO:
        return {**best, 'gm_match_method': 'address', 'gm_match_score': best_score}
    return None


# ---------------------------------------------------------------------------
# Match one record
# ---------------------------------------------------------------------------

def match_record(row: dict, street_col: str, pc_index: dict) -> dict:
    """
    Run component match first, fall back to address match.
    street_col differs between datasets:
      matched   -> 'street_normalised'
      prospects -> 'street_name_nl_norm'
    """
    pc           = str(row.get('postcode', '')).strip().zfill(4)
    src_street   = str(row.get(street_col, ''))
    src_hn_base  = house_number_base(str(row.get('house_number_base', '')))
    src_addr     = str(row.get('address_normalised', ''))

    # Method 1 — component
    hit = method1_component(src_street, src_hn_base, pc, pc_index)

    # Method 2 — full address fallback
    if hit is None:
        hit = method2_address(src_addr, pc, pc_index)

    return hit


# ---------------------------------------------------------------------------
# GM suffix from a matched Places result (or None)
# ---------------------------------------------------------------------------

def gm_suffix(hit: dict | None) -> str:
    if hit is None:
        return GM_NOTFOUND_SUFFIX
    raw_status = hit.get('gm_business_status', '')
    return PLACES_STATUS_MAP.get(raw_status, GM_NOTFOUND_SUFFIX)


# ---------------------------------------------------------------------------
# Process one dataset
# ---------------------------------------------------------------------------

def process_dataset(source_df: pd.DataFrame,
                    raw_df: pd.DataFrame,
                    street_col: str,
                    combined_tag_src_col: str,
                    label: str) -> pd.DataFrame:
    """
    combined_tag_src_col: the column whose value gets the GM suffix appended.
      matched   -> 'sellfi_kbo_combined_tag'
      prospects -> 'sellfi_kbo_combined_tag'  (value: SELLFI_NOTFOUND_KBO_ACTIVE)
    Output always writes to 'sellfi_kbo_gm_combined_tag'.
    """
    pc_index = build_pc_index(raw_df)
    not_found = sum(1 for r in raw_df.to_dict('records')
                    if r.get('gm_business_status') == 'NOT_FOUND')
    print(f'\n  {label}:')
    print(f'    Places index: {len(pc_index):,} postcode blocks')
    print(f'    NOT_FOUND in raw (no Places result): {not_found:,} / {len(raw_df):,}')

    # Add output columns
    for col in ['gm_place_id', 'gm_business_status', 'gm_result_tag',
                'gm_match_method', 'gm_match_score', 'gm_display_name',
                'gm_formatted_address', 'sellfi_kbo_gm_combined_tag']:
        source_df[col] = ''

    method_counts = {'component': 0, 'address': 0, 'none': 0}

    for idx, row in tqdm(source_df.iterrows(), total=len(source_df),
                         desc=f'Matching {label}'):
        hit    = match_record(row.to_dict(), street_col, pc_index)
        suffix = gm_suffix(hit)
        method = hit.get('gm_match_method', 'none') if hit else 'none'
        method_counts[method] = method_counts.get(method, 0) + 1

        base_tag = str(row.get(combined_tag_src_col, ''))
        source_df.at[idx, 'sellfi_kbo_gm_combined_tag'] = f'{base_tag}_{suffix}'
        source_df.at[idx, 'gm_place_id']          = hit.get('gm_place_id', '') if hit else ''
        source_df.at[idx, 'gm_business_status']   = hit.get('gm_business_status', 'NOT_MATCHED') if hit else 'NOT_MATCHED'
        source_df.at[idx, 'gm_result_tag']        = suffix
        source_df.at[idx, 'gm_match_method']      = method
        source_df.at[idx, 'gm_match_score']       = round(hit.get('gm_match_score', 0), 1) if hit else ''
        source_df.at[idx, 'gm_display_name']      = hit.get('gm_display_name', '') if hit else ''
        source_df.at[idx, 'gm_formatted_address'] = hit.get('gm_formatted_address', '') if hit else ''

    print(f'    Method 1 — component:        {method_counts["component"]:,}')
    print(f'    Method 2 — address fallback: {method_counts["address"]:,}')
    print(f'    No match (GM_NOTFOUND):      {method_counts["none"]:,}')

    return source_df


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    print('=== Stage 2c — Google Places Match (stage1-aligned component waterfall) ===\n')

    for p in [MATCHED_PATH, PROSPECTS_PATH, RAW_MATCHED, RAW_PROSPECTS]:
        if not p.exists():
            print(f'ERROR: Input not found: {p}')
            sys.exit(1)

    matched   = pd.read_csv(MATCHED_PATH,   dtype=str)
    prospects = pd.read_csv(PROSPECTS_PATH, dtype=str)
    raw_m     = pd.read_csv(RAW_MATCHED,    dtype=str)
    raw_p     = pd.read_csv(RAW_PROSPECTS,  dtype=str)

    print(f'stage1_kbo_matched.csv:      {len(matched):,} records')
    print(f'stage1_kbo_prospects.csv:    {len(prospects):,} records')
    print(f'gm_places_raw_matched.csv:   {len(raw_m):,} Places results')
    print(f'gm_places_raw_prospects.csv: {len(raw_p):,} Places results')

    # -----------------------------------------------------------------------
    # Dataset A — matched
    # Skip EXTRATERRITORIAL_ACTIVE, pass through unchanged
    # -----------------------------------------------------------------------
    process_mask = ~matched['pipeline_tag'].isin(SKIP_TAGS)
    subset_m     = matched[process_mask].copy()
    passthru_m   = matched[~process_mask].copy()
    print(f'\nDataset A — processing: {len(subset_m):,}  |  pass-through: {len(passthru_m):,}')

    subset_m = process_dataset(
        source_df          = subset_m,
        raw_df             = raw_m,
        street_col         = 'street_normalised',
        combined_tag_src_col = 'sellfi_kbo_combined_tag',
        label              = 'matched',
    )

    # Drop the old column, keep only the new one
    if 'sellfi_kbo_combined_tag' in subset_m.columns:
        subset_m = subset_m.drop(columns=['sellfi_kbo_combined_tag'])
    if 'sellfi_kbo_combined_tag' in passthru_m.columns:
        passthru_m = passthru_m.rename(columns={'sellfi_kbo_combined_tag': 'sellfi_kbo_gm_combined_tag'})

    out_matched = pd.concat([passthru_m, subset_m], ignore_index=True)
    out_matched.to_csv(OUT_MATCHED, index=False, encoding='utf-8')
    print(f'\nWritten -> {OUT_MATCHED}  ({len(out_matched):,} rows)')

    # -----------------------------------------------------------------------
    # Dataset B — prospects
    # All records processed; combined tag built from pipeline_tag column
    # -----------------------------------------------------------------------
    print()
    out_prospects = process_dataset(
        source_df          = prospects.copy(),
        raw_df             = raw_p,
        street_col         = 'street_name_nl_norm',
        combined_tag_src_col = 'sellfi_kbo_combined_tag',
        label              = 'prospects',
    )
    out_prospects.to_csv(OUT_PROSPECTS, index=False, encoding='utf-8')
    print(f'\nWritten -> {OUT_PROSPECTS}  ({len(out_prospects):,} rows)')

    # -----------------------------------------------------------------------
    # Summary
    # -----------------------------------------------------------------------
    print('\n--- stage2c_gm_matched.csv — sellfi_kbo_gm_combined_tag (top 15) ---')
    counts_m = out_matched['sellfi_kbo_gm_combined_tag'].value_counts()
    for tag, cnt in counts_m.head(15).items():
        print(f'  {tag:<55} {cnt:>6,}  ({cnt/len(out_matched)*100:.1f}%)')

    print('\n--- stage2c_gm_prospects.csv — sellfi_kbo_gm_combined_tag (top 10) ---')
    counts_p = out_prospects['sellfi_kbo_gm_combined_tag'].value_counts()
    for tag, cnt in counts_p.head(10).items():
        print(f'  {tag:<55} {cnt:>6,}  ({cnt/len(out_prospects)*100:.1f}%)')

    print('\nStage 2c complete.')


if __name__ == '__main__':
    main()
