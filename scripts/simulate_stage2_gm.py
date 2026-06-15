"""
simulate_stage2_gm.py
Simulate stage2b (Places raw results) and stage2c (matching + tagging) without
a real Google Places API key.

Synthetic Places results are generated from the source records' own address data,
so the component matching in stage2c finds them — giving a realistic picture of
what the output distribution would look like when real API results come in.

Business status is assigned using tag-informed probabilities based on what each
KBO/SellFi status combination tells us about likely venue state:

  KBO_ACTIVE   → 78% OPERATIONAL, 8% CLOSED_PERMANENTLY, 6% CLOSED_TEMPORARILY, 8% NOT_FOUND
  KBO_INACTIVE → 12% OPERATIONAL, 62% CLOSED_PERMANENTLY, 5% CLOSED_TEMPORARILY, 21% NOT_FOUND
  KBO_NOTFOUND → 45% OPERATIONAL, 22% CLOSED_PERMANENTLY, 7% CLOSED_TEMPORARILY, 26% NOT_FOUND
  Prospects    → 72% OPERATIONAL, 10% CLOSED_PERMANENTLY, 5% CLOSED_TEMPORARILY, 13% NOT_FOUND

Outputs written to the same paths stage2c uses — downstream scripts unaffected.

Inputs:  data/processed/stage1_kbo_matched.csv
         data/processed/stage1_kbo_prospects.csv
Outputs: data/processed/gm_places_raw_matched.csv   (simulated)
         data/processed/gm_places_raw_prospects.csv  (simulated)
         data/processed/stage2c_gm_matched.csv
         data/processed/stage2c_gm_prospects.csv
"""

import re
import sys
import random
import pandas as pd
from pathlib import Path
from tqdm import tqdm
from rapidfuzz import fuzz

sys.path.insert(0, str(Path(__file__).resolve().parent))
from utils.normalise import normalise_address, normalise_street, house_number_base

ROOT = Path(__file__).resolve().parent.parent

MATCHED_PATH   = ROOT / 'data' / 'processed' / 'stage1_kbo_matched.csv'
PROSPECTS_PATH = ROOT / 'data' / 'processed' / 'stage1_kbo_prospects.csv'
OUT_RAW_M      = ROOT / 'data' / 'processed' / 'gm_places_raw_matched.csv'
OUT_RAW_P      = ROOT / 'data' / 'processed' / 'gm_places_raw_prospects.csv'
OUT_MATCHED    = ROOT / 'data' / 'processed' / 'stage2c_gm_matched.csv'
OUT_PROSPECTS  = ROOT / 'data' / 'processed' / 'stage2c_gm_prospects.csv'

RANDOM_SEED = 42

# ---------------------------------------------------------------------------
# Status probabilities by pipeline_tag
# ---------------------------------------------------------------------------
STATUS_PROBS = {
    'KBO_ACTIVE': [
        ('OPERATIONAL',        0.78),
        ('CLOSED_PERMANENTLY', 0.08),
        ('CLOSED_TEMPORARILY', 0.06),
        ('NOT_FOUND',          0.08),
    ],
    'KBO_INACTIVE': [
        ('OPERATIONAL',        0.12),
        ('CLOSED_PERMANENTLY', 0.62),
        ('CLOSED_TEMPORARILY', 0.05),
        ('NOT_FOUND',          0.21),
    ],
    'KBO_NOTFOUND': [
        ('OPERATIONAL',        0.45),
        ('CLOSED_PERMANENTLY', 0.22),
        ('CLOSED_TEMPORARILY', 0.07),
        ('NOT_FOUND',          0.26),
    ],
    'PROSPECTS': [
        ('OPERATIONAL',        0.72),
        ('CLOSED_PERMANENTLY', 0.10),
        ('CLOSED_TEMPORARILY', 0.05),
        ('NOT_FOUND',          0.13),
    ],
    'DEFAULT': [
        ('OPERATIONAL',        0.60),
        ('CLOSED_PERMANENTLY', 0.15),
        ('CLOSED_TEMPORARILY', 0.05),
        ('NOT_FOUND',          0.20),
    ],
}

def draw_status(pipeline_tag: str, probs_key: str = None) -> str:
    key    = probs_key or pipeline_tag
    probs  = STATUS_PROBS.get(key, STATUS_PROBS['DEFAULT'])
    statuses, weights = zip(*probs)
    return random.choices(statuses, weights=weights, k=1)[0]


# ---------------------------------------------------------------------------
# Synthetic Places result builder
# Uses the source record's own address so stage2c matching succeeds
# ---------------------------------------------------------------------------

def make_places_row(record_id: str, row: dict, status: str) -> dict:
    """
    Build a synthetic gm_places_raw row from source record's own address.
    Formatted address mirrors the Places API format:
    "{street} {house_number}, {postcode} {city}, Belgium"
    """
    street = str(row.get('street_name', row.get('street_name_nl_norm', ''))).strip()
    hn     = str(row.get('house_number', row.get('house_number_base', ''))).strip()
    pc     = str(row.get('postcode', '')).strip().zfill(4)
    city   = str(row.get('city', '')).strip()
    name   = str(row.get('venue_name', '')).strip()

    formatted = f'{street} {hn}, {pc} {city}, Belgium'.strip(', ')

    return {
        'record_id':            record_id,
        'gm_place_id':          f'SIM_{record_id}',
        'gm_business_status':   status,
        'gm_display_name':      name,
        'gm_formatted_address': formatted,
        'gm_postcode':          pc,
        'gm_lat':               row.get('lat', ''),
        'gm_lng':               row.get('lng', ''),
    }


def generate_raw(df: pd.DataFrame, id_col: str, probs_key: str,
                 label: str) -> list[dict]:
    rows = []
    for _, row in tqdm(df.iterrows(), total=len(df), desc=f'Simulating {label}'):
        record_id = str(row.get(id_col, ''))
        tag       = str(row.get('pipeline_tag', ''))
        status    = draw_status(tag, probs_key=probs_key if probs_key else None)

        if status == 'NOT_FOUND':
            rows.append({
                'record_id':            record_id,
                'gm_place_id':          '',
                'gm_business_status':   'NOT_FOUND',
                'gm_display_name':      '',
                'gm_formatted_address': '',
                'gm_postcode':          '',
                'gm_lat':               '',
                'gm_lng':               '',
            })
        else:
            rows.append(make_places_row(record_id, row.to_dict(), status))
    return rows


# ---------------------------------------------------------------------------
# Stage 2c matching logic (copied from stage2c_gm_match.py)
# ---------------------------------------------------------------------------

SCORE_AUTO        = 85
SKIP_TAGS         = {'EXTRATERRITORIAL_ACTIVE'}
PLACES_STATUS_MAP = {
    'OPERATIONAL':        'GM_ACTIVE',
    'CLOSED_PERMANENTLY': 'GM_INACTIVE',
    'CLOSED_TEMPORARILY': 'GM_TEMPCLOSED',
    'NOT_FOUND':          'GM_NOTFOUND',
}
GM_NOTFOUND_SUFFIX = 'GM_NOTFOUND'

_HN_AT_END = re.compile(r'^(.*?)\s+(\d+\S*)$')


def split_places_address(formatted_address: str) -> tuple[str, str]:
    segment = formatted_address.split(',')[0].strip()
    m = _HN_AT_END.match(segment)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return segment, ''


def build_pc_index(raw_df: pd.DataFrame) -> dict[str, list[dict]]:
    index: dict[str, list[dict]] = {}
    for rec in raw_df.to_dict('records'):
        pc = str(rec.get('gm_postcode', '')).strip().zfill(4)
        if not pc or pc == '0000':
            continue
        street_raw, hn_raw = split_places_address(str(rec.get('gm_formatted_address', '')))
        rec['gm_street_norm']        = normalise_street(street_raw)
        rec['gm_house_base']         = house_number_base(hn_raw)
        rec['gm_address_normalised'] = normalise_address(street_raw, hn_raw, pc)
        index.setdefault(pc, []).append(rec)
    return index


def method1_component(src_street: str, src_hn: int | None,
                      pc: str, pc_index: dict) -> dict | None:
    best, best_score = None, -1.0
    for place in pc_index.get(pc, []):
        gm_street = place.get('gm_street_norm', '')
        if not gm_street:
            continue
        score = fuzz.token_sort_ratio(src_street, gm_street)
        if score < SCORE_AUTO:
            continue
        gm_hn = place.get('gm_house_base')
        if src_hn is not None and gm_hn is not None:
            if src_hn != gm_hn:
                continue
        if score > best_score:
            best_score, best = score, place
    if best is not None:
        return {**best, 'gm_match_method': 'component', 'gm_match_score': best_score}
    return None


def method2_address(src_addr: str, pc: str, pc_index: dict) -> dict | None:
    best, best_score = None, -1.0
    for place in pc_index.get(pc, []):
        gm_addr = place.get('gm_address_normalised', '')
        if not gm_addr:
            continue
        score = fuzz.token_sort_ratio(src_addr, gm_addr)
        if score > best_score:
            best_score, best = score, place
    if best is not None and best_score >= SCORE_AUTO:
        return {**best, 'gm_match_method': 'address', 'gm_match_score': best_score}
    return None


def match_record(row: dict, street_col: str, pc_index: dict) -> dict | None:
    pc          = str(row.get('postcode', '')).strip().zfill(4)
    src_street  = str(row.get(street_col, ''))
    src_hn      = house_number_base(str(row.get('house_number_base', '')))
    src_addr    = str(row.get('address_normalised', ''))
    hit = method1_component(src_street, src_hn, pc, pc_index)
    if hit is None:
        hit = method2_address(src_addr, pc, pc_index)
    return hit


def process_dataset(source_df: pd.DataFrame, raw_df: pd.DataFrame,
                    street_col: str, combined_tag_src_col: str,
                    label: str) -> pd.DataFrame:
    pc_index = build_pc_index(raw_df)

    for col in ['gm_place_id', 'gm_business_status', 'gm_result_tag',
                'gm_match_method', 'gm_match_score', 'gm_display_name',
                'gm_formatted_address', 'sellfi_kbo_gm_combined_tag']:
        source_df[col] = ''

    method_counts = {'component': 0, 'address': 0, 'none': 0}

    for idx, row in tqdm(source_df.iterrows(), total=len(source_df),
                         desc=f'Matching {label}'):
        hit    = match_record(row.to_dict(), street_col, pc_index)
        suffix = PLACES_STATUS_MAP.get(
            hit.get('gm_business_status', '') if hit else '', GM_NOTFOUND_SUFFIX
        )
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
    print(f'    No match:                    {method_counts["none"]:,}')
    return source_df


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    print('=== Stage 2 Simulation (no API key required) ===')
    print(f'    Random seed: {RANDOM_SEED}\n')

    random.seed(RANDOM_SEED)

    matched   = pd.read_csv(MATCHED_PATH,   dtype=str)
    prospects = pd.read_csv(PROSPECTS_PATH, dtype=str)
    print(f'Loaded: {len(matched):,} matched  |  {len(prospects):,} prospects\n')

    # -----------------------------------------------------------------------
    # Step 1 — Generate synthetic Places raw results
    # -----------------------------------------------------------------------
    print('--- Step 1: Generating synthetic Places raw results ---')

    skip_mask  = matched['pipeline_tag'].isin(SKIP_TAGS)
    subset_m   = matched[~skip_mask]

    raw_m_rows = generate_raw(subset_m,  id_col='poc_id',
                               probs_key=None, label='matched')
    raw_p_rows = generate_raw(prospects, id_col='establishment_number',
                               probs_key='PROSPECTS', label='prospects')

    raw_m_df = pd.DataFrame(raw_m_rows)
    raw_p_df = pd.DataFrame(raw_p_rows)

    raw_m_df.to_csv(OUT_RAW_M, index=False, encoding='utf-8')
    raw_p_df.to_csv(OUT_RAW_P, index=False, encoding='utf-8')
    print(f'\nWritten -> {OUT_RAW_M}  ({len(raw_m_df):,} rows)')
    print(f'Written -> {OUT_RAW_P}  ({len(raw_p_df):,} rows)')

    print('\n  Simulated status distribution — matched:')
    for status, cnt in raw_m_df['gm_business_status'].value_counts().items():
        print(f'    {status:<25} {cnt:>6,}  ({cnt/len(raw_m_df)*100:.1f}%)')

    print('\n  Simulated status distribution — prospects:')
    for status, cnt in raw_p_df['gm_business_status'].value_counts().items():
        print(f'    {status:<25} {cnt:>6,}  ({cnt/len(raw_p_df)*100:.1f}%)')

    # -----------------------------------------------------------------------
    # Step 2 — Run stage2c matching
    # -----------------------------------------------------------------------
    print('\n--- Step 2: Running stage2c matching ---')

    process_mask = ~matched['pipeline_tag'].isin(SKIP_TAGS)
    subset_m2    = matched[process_mask].copy()
    passthru_m   = matched[~process_mask].copy()

    subset_m2 = process_dataset(
        source_df            = subset_m2,
        raw_df               = raw_m_df,
        street_col           = 'street_normalised',
        combined_tag_src_col = 'sellfi_kbo_combined_tag',
        label                = 'matched',
    )

    if 'sellfi_kbo_combined_tag' in subset_m2.columns:
        subset_m2 = subset_m2.drop(columns=['sellfi_kbo_combined_tag'])
    if 'sellfi_kbo_combined_tag' in passthru_m.columns:
        passthru_m = passthru_m.rename(
            columns={'sellfi_kbo_combined_tag': 'sellfi_kbo_gm_combined_tag'}
        )

    out_matched = pd.concat([passthru_m, subset_m2], ignore_index=True)
    out_matched.to_csv(OUT_MATCHED, index=False, encoding='utf-8')
    print(f'\nWritten -> {OUT_MATCHED}  ({len(out_matched):,} rows)')

    print()
    out_prospects = process_dataset(
        source_df            = prospects.copy(),
        raw_df               = raw_p_df,
        street_col           = 'street_name_nl_norm',
        combined_tag_src_col = 'sellfi_kbo_combined_tag',
        label                = 'prospects',
    )
    out_prospects.to_csv(OUT_PROSPECTS, index=False, encoding='utf-8')
    print(f'\nWritten -> {OUT_PROSPECTS}  ({len(out_prospects):,} rows)')

    # -----------------------------------------------------------------------
    # Summary
    # -----------------------------------------------------------------------
    total_m = len(out_matched)
    total_p = len(out_prospects)

    print('\n' + '='*65)
    print('SIMULATED OUTPUT SUMMARY')
    print('='*65)

    print(f'\n--- stage2c_gm_matched.csv  ({total_m:,} records) ---')
    print(f'{"Tag":<55} {"Count":>6}  {"Pct":>6}')
    print('-'*65)
    for tag, cnt in out_matched['sellfi_kbo_gm_combined_tag'].value_counts().items():
        print(f'{tag:<55} {cnt:>6,}  {cnt/total_m*100:>5.1f}%')

    print(f'\n--- stage2c_gm_prospects.csv  ({total_p:,} records) ---')
    print(f'{"Tag":<55} {"Count":>6}  {"Pct":>6}')
    print('-'*65)
    for tag, cnt in out_prospects['sellfi_kbo_gm_combined_tag'].value_counts().items():
        print(f'{tag:<55} {cnt:>6,}  {cnt/total_p*100:>5.1f}%')

    # Key actionable numbers
    print('\n--- Key actionable numbers ---')

    archive_m = out_matched['sellfi_kbo_gm_combined_tag'].str.endswith('_GM_INACTIVE').sum()
    confirmed = out_matched['sellfi_kbo_gm_combined_tag'].str.contains('KBO_ACTIVE_GM_ACTIVE').sum()
    conflict  = out_matched['sellfi_kbo_gm_combined_tag'].str.contains('KBO_INACTIVE_GM_ACTIVE').sum()

    top_prospects = out_prospects[
        out_prospects['sellfi_kbo_gm_combined_tag'] == 'SELLFI_NOTFOUND_KBO_ACTIVE_GM_ACTIVE'
    ]
    low_prospects = out_prospects[
        out_prospects['sellfi_kbo_gm_combined_tag'] == 'SELLFI_NOTFOUND_KBO_ACTIVE_GM_NOTFOUND'
    ]

    print(f'  Confirmed active (KBO_ACTIVE + GM_ACTIVE):          {confirmed:>6,}')
    print(f'  Archive queue (any _GM_INACTIVE):                   {archive_m:>6,}')
    print(f'  KBO inactive but GM still active (review):          {conflict:>6,}')
    print(f'  New prospects — GM confirmed (GM_ACTIVE):           {len(top_prospects):>6,}')
    print(f'  New prospects — no GM confirmation (GM_NOTFOUND):   {len(low_prospects):>6,}')

    print('\n[SIMULATION] Results are illustrative — real API calls will differ.')
    print('             Re-run stage2b_gm_fetch.py + stage2c_gm_match.py once API key is available.')


if __name__ == '__main__':
    main()
