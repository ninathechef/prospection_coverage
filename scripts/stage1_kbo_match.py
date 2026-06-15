"""
stage1_kbo_match.py
Match SellFi records against KBO using postcode-blocked component matching.

Method — Component: street fuzzy (NL or FR) >= 85 + house number exact match only.
No review queue: anything below auto-match threshold is KBO_NOT_FOUND.
A sub-check then searches all KBO (any NACE) to classify KBO_NOT_FOUND as
KBO_INACTIVE, KBO_ACTIVE_WRONGNACE, or KBO_MISSING.

Outputs:
  1. data/processed/stage1_kbo_matched.csv
       All SellFi records with KBO match columns + sellfi_kbo_combined_tag.
       Combined tag format: SELLFI_<sellfi_status>_<kbo_pipeline_tag>
       e.g. SELLFI_ACTIVE_KBO_ACTIVE, SELLFI_INACTIVE_KBO_MISSING

  2. data/processed/stage1_kbo_prospects.csv
       KBO tier 1-2 active establishments NOT matched to any SellFi record.
       Tagged SELLFI_NOTFOUND_KBO_ACTIVE — these are new prospect candidates.

Input:  data/processed/stage0_special_cases.csv
        data/raw/kbo_belgium.csv  (all NACE codes, establishment level)
Cost:   Free
"""

import sys
import pandas as pd
from pathlib import Path
from tqdm import tqdm

sys.path.insert(0, str(Path(__file__).resolve().parent))
from utils.fuzzy_match import (
    best_component_match, best_address_match,
    assign_kbo_tag, SCORE_AUTO,
)

INPUT_PATH     = Path(__file__).resolve().parent.parent / 'data' / 'processed' / 'stage0_special_cases.csv'
KBO_PATH       = Path(__file__).resolve().parent.parent / 'data' / 'raw' / 'kbo_belgium.csv'
OUTPUT_PATH    = Path(__file__).resolve().parent.parent / 'data' / 'processed' / 'stage1_kbo_matched.csv'
PROSPECTS_PATH = Path(__file__).resolve().parent.parent / 'data' / 'processed' / 'stage1_kbo_prospects.csv'

# Records with these tags are skipped — already resolved
SKIP_TAGS = {'IMMO_EXCLUDE', 'EXTRATERRITORIAL_ACTIVE'}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def build_postcode_index(kbo: pd.DataFrame) -> dict[str, list[dict]]:
    """Index KBO records by postcode for fast blocking."""
    index: dict[str, list[dict]] = {}
    for row in kbo.to_dict('records'):
        pc = str(row.get('postcode', '')).strip().zfill(4)
        index.setdefault(pc, []).append(row)
    return index


def step_subcheck(sellfi_row: dict, kbo_all_index: dict) -> str:
    """
    Sub-check for KBO_NOT_FOUND: search the same postcode for any KBO record
    regardless of NACE or status to detect closures and business-type changes.
    """
    pc = str(sellfi_row.get('postcode', '')).strip().zfill(4)
    block = kbo_all_index.get(pc, [])
    if not block:
        return 'KBO_NOTFOUND'

    best = best_address_match(sellfi_row['address_normalised'], block)
    if best is None or best['match_score'] < SCORE_AUTO:
        return 'KBO_NOTFOUND'

    kbo_status = str(best.get('status', '')).strip()
    nace = str(best.get('nace_code', ''))[:4]
    target_nace = {
        '5630', '5611', '5610', '5612', '5629', '5621', '5622',
        '5510', '9311', '9312', '9319', '9329', '9200',
    }
    if kbo_status.lower() == 'stopped' or best.get('address_struck_off_date', ''):
        return 'KBO_INACTIVE'
    if nace not in target_nace:
        return 'KBO_ACTIVE_WRONGNACE'
    return 'KBO_NOTFOUND'


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    print('=== Stage 1 — KBO Address Matching ===\n')

    for p in [INPUT_PATH, KBO_PATH]:
        if not p.exists():
            print(f'ERROR: Input not found: {p}')
            sys.exit(1)

    df = pd.read_csv(INPUT_PATH, dtype=str)
    kbo_full = pd.read_csv(KBO_PATH, dtype=str)
    kbo = kbo_full[kbo_full['nace_tier'].astype(float) <= 2].copy()

    print(f'SellFi records:        {len(df):,}')
    print(f'KBO total (all NACE):  {len(kbo_full):,}')
    print(f'KBO target (tier 1-2): {len(kbo):,}')

    kbo_index     = build_postcode_index(kbo)
    kbo_all_index = build_postcode_index(kbo_full)

    print(f'KBO postcode blocks: {len(kbo_index):,}\n')

    # Add output columns
    df['kbo_establishment_number'] = ''
    df['kbo_enterprise_number']    = ''
    df['kbo_nace_code']            = ''
    df['kbo_nace_tier']            = ''
    df['kbo_match_score']          = ''
    df['kbo_match_method']         = ''
    df['kbo_match_status']         = ''

    process_mask = ~df['pipeline_tag'].isin(SKIP_TAGS)
    to_process   = df[process_mask].copy()
    skipped      = len(df) - len(to_process)
    print(f'Processing: {len(to_process):,}  |  Skipped (already tagged): {skipped:,}')

    results = []
    matched_establishment_numbers = set()

    for idx, row in tqdm(to_process.iterrows(), total=len(to_process), desc='Matching'):
        pc          = str(row.get('postcode', '')).strip().zfill(4)
        street_norm = str(row.get('street_normalised', ''))
        block       = kbo_index.get(pc, [])

        raw_hn = row.get('house_number_base', '')
        try:
            hn_base = int(float(str(raw_hn))) if str(raw_hn).strip() not in ('', 'nan', 'None') else None
        except (ValueError, TypeError):
            hn_base = None

        match = None
        score = 0.0

        m1 = best_component_match(street_norm, hn_base, block)
        if m1:
            score = m1['match_score']
            match = m1

        kbo_status = match.get('status', '') if match else ''
        tag = assign_kbo_tag(match, score, kbo_status)

        if tag == 'KBO_NOT_FOUND':
            match = None  # don't record partial match details
            score = 0.0
            kbo_status = ''
            tag = step_subcheck(row.to_dict(), kbo_all_index)
        else:
            est_num = match.get('establishment_number', '') if match else ''
            if est_num:
                matched_establishment_numbers.add(est_num)

        results.append({
            'idx':                      idx,
            'pipeline_tag':             tag,
            'kbo_establishment_number': match.get('establishment_number', '') if match else '',
            'kbo_enterprise_number':    match.get('enterprise_number', '') if match else '',
            'kbo_nace_code':            match.get('nace_code', '') if match else '',
            'kbo_nace_tier':            match.get('nace_tier', '') if match else '',
            'kbo_match_score':          round(score, 1) if score else '',
            'kbo_match_method':         match.get('match_method', '') if match else '',
            'kbo_match_status':         kbo_status,
        })

    # Apply results back to dataframe
    res_df = pd.DataFrame(results).set_index('idx')
    df.loc[process_mask, 'pipeline_tag']             = res_df['pipeline_tag']
    df.loc[process_mask, 'kbo_establishment_number'] = res_df['kbo_establishment_number']
    df.loc[process_mask, 'kbo_enterprise_number']    = res_df['kbo_enterprise_number']
    df.loc[process_mask, 'kbo_nace_code']            = res_df['kbo_nace_code']
    df.loc[process_mask, 'kbo_nace_tier']            = res_df['kbo_nace_tier']
    df.loc[process_mask, 'kbo_match_score']          = res_df['kbo_match_score']
    df.loc[process_mask, 'kbo_match_method']         = res_df['kbo_match_method']
    df.loc[process_mask, 'kbo_match_status']         = res_df['kbo_match_status']

    # Combined SellFi + KBO status tag
    df['sellfi_kbo_combined_tag'] = (
        'SELLFI_' + df['sellfi_status'].fillna('UNKNOWN') + '_' + df['pipeline_tag'].fillna('UNKNOWN')
    )

    df.to_csv(OUTPUT_PATH, index=False, encoding='utf-8')
    print(f'\nFile 1 written -> {OUTPUT_PATH}')

    # -----------------------------------------------------------------------
    # File 2 — KBO active tier 1-2 records NOT found in SellFi
    # -----------------------------------------------------------------------
    kbo_active = kbo[
        (kbo['status'].str.strip().str.lower() == 'active') &
        (kbo['address_struck_off_date'].fillna('').str.strip().str.lower().isin(['', 'nan']))
    ].copy()

    prospects = kbo_active[
        ~kbo_active['establishment_number'].isin(matched_establishment_numbers)
    ].copy()
    prospects['sellfi_kbo_combined_tag'] = 'SELLFI_NOTFOUND_KBO_ACTIVE'

    prospects.to_csv(PROSPECTS_PATH, index=False, encoding='utf-8')
    print(f'File 2 written -> {PROSPECTS_PATH}')

    # -----------------------------------------------------------------------
    # Summary
    # -----------------------------------------------------------------------
    counts = df['pipeline_tag'].value_counts()
    total  = len(df)
    print('\n--- Stage 1 results (SellFi pipeline tags) ---')
    for tag in ['KBO_ACTIVE', 'KBO_INACTIVE', 'KBO_ACTIVE_WRONGNACE', 'KBO_NOTFOUND',
                'IMMO_EXCLUDE', 'EXTRATERRITORIAL_ACTIVE']:
        cnt = counts.get(tag, 0)
        print(f'  {tag}: {cnt:,}  ({cnt/total*100:.1f}%)')

    print('\n--- SellFi vs KBO combined tags ---')
    for tag, cnt in df['sellfi_kbo_combined_tag'].value_counts().items():
        print(f'  {tag}: {cnt:,}  ({cnt/total*100:.1f}%)')

    print(f'\n--- File 2: KBO prospects not in SellFi ---')
    print(f'  KBO active tier 1-2 total:     {len(kbo_active):,}')
    print(f'  Matched to SellFi:             {len(matched_establishment_numbers):,}')
    print(f'  SELLFI_NOTFOUND_KBO_ACTIVE:    {len(prospects):,}')

    unresolved_pcs = set(df[~df['pipeline_tag'].isin(SKIP_TAGS)]['postcode'].str.zfill(4).dropna().unique())
    gaps = unresolved_pcs - set(kbo_index.keys())
    if gaps:
        print(f'\nNOTE: {len(gaps):,} SellFi postcodes with no KBO records: '
              f'{sorted(gaps)[:10]}{"..." if len(gaps) > 10 else ""}')

    print('\nStage 1 complete.')


if __name__ == '__main__':
    main()
