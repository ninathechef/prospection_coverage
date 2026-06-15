"""
stage3_output.py
Routes all records to output CSVs and writes pipeline_summary.txt.

Input:  data/processed/stage2c_gm_matched.csv
Output:
  output/1_archive_queue.csv          -- stale/closed venues to archive
  output/2_sellfi_import_batch.csv    -- net-new prospect candidates
  output/3_rep_review_list.csv        -- records needing human review
  output/4_manual_check_queue.csv     -- unresolvable / spot-check needed
  output/pipeline_summary.txt         -- metrics + stakeholder narrative
Cost: Free
"""

import sys
import pandas as pd
from pathlib import Path
from datetime import date

INPUT_PATH   = Path(__file__).resolve().parent.parent / 'data' / 'processed' / 'stage2c_gm_matched.csv'
OUTPUT_DIR   = Path(__file__).resolve().parent.parent / 'output'
SUMMARY_PATH = OUTPUT_DIR / 'pipeline_summary.txt'

# Combined tag values
TAG_STALE    = 'SELLFI_ACTIVE_KBO_INACTIVE_GM_INACTIVE'
TAG_PROSPECT = 'SELLFI_NOTFOUND_KBO_ACTIVE_GM_ACTIVE'

NACE_CODES = '5630, 5611, 5610, 5612, 5629, 5621, 5622, 5510, 9311, 9312, 9319, 9329, 9200'


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def pct(n, total):
    return f'{n / total * 100:.1f}' if total else '0.0'


def data_completion_rate(df: pd.DataFrame) -> float:
    """Average field completion across 8 required fields per record."""
    fields = ['venue_name', 'street_name', 'postcode', 'city',
              'kbo_nace_code', 'phone', 'lat', 'gm_status']
    present = [f for f in fields if f in df.columns]
    if not present:
        return 0.0
    filled = df[present].apply(lambda col: col.notna() & (col.astype(str).str.strip() != ''))
    return filled.mean().mean() * 100


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    print('=== Stage 3 — Output Routing ===\n')

    if not INPUT_PATH.exists():
        print(f'ERROR: Required file not found: {INPUT_PATH}')
        sys.exit(1)

    df = pd.read_csv(INPUT_PATH, dtype=str)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    total = len(df)
    tag_col = 'sellfi_kbo_combined_tag'

    if tag_col not in df.columns:
        print(f'ERROR: Column "{tag_col}" not found in input. Columns: {list(df.columns)}')
        sys.exit(1)

    counts = df[tag_col].value_counts()
    print(f'Input records:  {total:,}')
    print(f'\nCombined tag breakdown:')
    for tag, n in counts.items():
        print(f'  {tag}: {n:,}')

    # ------------------------------------------------------------------
    # Output List 1 — Archive Queue (stale records)
    # ------------------------------------------------------------------
    archive = df[df[tag_col] == TAG_STALE].copy()
    archive.to_csv(OUTPUT_DIR / '1_archive_queue.csv', index=False, encoding='utf-8')

    # ------------------------------------------------------------------
    # Output List 2 — SellFi Import Batch (net-new prospects)
    # ------------------------------------------------------------------
    import_batch = df[df[tag_col] == TAG_PROSPECT].copy()
    import_batch['confidence_level']  = 'High'
    import_batch['suggested_cluster'] = 'P1'
    import_batch['spot_check_needed'] = False
    import_batch.to_csv(OUTPUT_DIR / '2_sellfi_import_batch.csv', index=False, encoding='utf-8')

    # ------------------------------------------------------------------
    # Output List 3 — Rep Review List
    # ------------------------------------------------------------------
    REVIEW_TAGS = {
        'SELLFI_NOTFOUND_KBO_ACTIVE_GM_INACTIVE',
        'SELLFI_NOTFOUND_KBO_ACTIVE_GM_NOTFOUND',
    }
    review = df[df[tag_col].isin(REVIEW_TAGS)].copy()
    review['spot_check_result'] = ''
    review.to_csv(OUTPUT_DIR / '3_rep_review_list.csv', index=False, encoding='utf-8')

    print(f'\nOutput list sizes:')
    print(f'  1_archive_queue:        {len(archive):,}')
    print(f'  2_sellfi_import_batch:  {len(import_batch):,}')
    print(f'  3_rep_review_list:      {len(review):,}')

    # ------------------------------------------------------------------
    # Metrics
    # ------------------------------------------------------------------
    n_stale      = len(archive)
    n_prospects  = len(import_batch)
    n_review     = len(review)

    stale_rate       = n_stale / total * 100 if total else 0
    completion_rate  = data_completion_rate(import_batch) if n_prospects else 0
    auto_count       = n_stale + n_prospects
    auto_rate        = auto_count / total * 100 if total else 0

    # ------------------------------------------------------------------
    # Write pipeline_summary.txt
    # ------------------------------------------------------------------
    run_date = date.today().strftime('%Y-%m-%d')

    summary = f"""=== BELGIUM — PIPELINE SUMMARY ===
Run date: {run_date}
Market: Belgium (full)
NACE codes: {NACE_CODES}

INPUT
  Total records in stage2c_gm_matched:     {total:,}

COMBINED TAG BREAKDOWN
"""
    for tag, n in counts.items():
        summary += f'  {tag:<45} {n:>6} ({pct(n, total)}%)\n'

    summary += f"""
OUTPUT LISTS
  1_archive_queue        (stale — {TAG_STALE}):
    Records: {n_stale:,}

  2_sellfi_import_batch  (prospects — {TAG_PROSPECT}):
    Records: {n_prospects:,}

  3_rep_review_list      (SELLFI_NOTFOUND_KBO_ACTIVE_GM_INACTIVE / GM_NOTFOUND):
    Records: {n_review:,}

-- PROJECT SUCCESS METRICS -----------------------------------------

METRIC-01 . Stale Closed Rate — target <= 5%
  Formula: SELLFI_ACTIVE_KBO_INACTIVE_GM_INACTIVE / Total x 100
  Stale records:                           {n_stale:,}
  Stale rate:                              {stale_rate:.1f}%   [target: <= 5%]

METRIC-02 . Prospect Data Completion Rate — target >= 80%
  Required fields (8): venue name, street, postcode, city, NACE/venue type,
                        phone, GPS coordinates, gm_business_status
  Avg completion (import batch):           {completion_rate:.1f}%   [target: >= 80%]

METRIC-03 . Pipeline Automation Rate — target >= 85%
  Auto-classified (stale + prospects):     {auto_count:,}
  Manual review needed:                    {n_review:,}
  Automation rate:                         {auto_rate:.1f}%   [target: >= 85%]

-- STAKEHOLDER NARRATIVE -------------------------------------------

"In Belgium, we processed {total:,} on-trade records against KBO and Google Maps.
We identified {n_stale:,} stale records ({stale_rate:.1f}%) showing closed venues as active.
We found {n_prospects:,} net-new prospects confirmed active by both KBO and GM —
ready for import into SellFi at zero incremental cost.
The remaining {n_review:,} records require rep review before action."
"""

    with open(SUMMARY_PATH, 'w', encoding='utf-8') as f:
        f.write(summary)

    print(f'\nWritten -> {SUMMARY_PATH}')
    print('\n' + summary)
    print('Stage 3 complete.')


if __name__ == '__main__':
    main()
