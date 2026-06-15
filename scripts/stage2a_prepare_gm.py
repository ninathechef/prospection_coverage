"""
stage2a_prepare_gm.py
Enrich sellfi_kbo_combined_tag with Google Maps status suffix.

For each record in stage1_kbo_matched.csv:
  1. If gm_status column already has a value -> map it directly (no API call).
  2. If gm_status is blank -> call Google Places API to get live status.

The GM status is appended to sellfi_kbo_combined_tag as a suffix:
  OPERATIONAL        -> _GM_ACTIVE
  CLOSED_PERMANENTLY -> _GM_INACTIVE
  CLOSED_TEMPORARILY -> _GM_TEMPCLOSED
  not found / unknown -> _GM_NOTFOUND

Example:
  SELLFI_ACTIVE_KBO_ACTIVE + OPERATIONAL -> SELLFI_ACTIVE_KBO_ACTIVE_GM_ACTIVE

EXTRATERRITORIAL_ACTIVE records are skipped and passed through unchanged.

Re-running is safe — results cached by poc_id in gm_places_cache.json.
The full field mask (location + addressComponents) is fetched here so that
stage2b_gm_fetch.py can reuse the same cache without duplicate API calls.

Input:  data/processed/stage1_kbo_matched.csv
Output: data/processed/stage2a_gm_prepared.csv
Cache:  data/processed/gm_places_cache.json
Cost:   ~$0.017 per uncached Places Text Search call
"""

import os
import sys
import json
import time
import pandas as pd
import requests
from pathlib import Path
from tqdm import tqdm
from dotenv import load_dotenv

load_dotenv()

ROOT = Path(__file__).resolve().parent.parent

INPUT_PATH  = ROOT / 'data' / 'processed' / 'stage1_kbo_matched.csv'
OUTPUT_PATH = ROOT / 'data' / 'processed' / 'stage2a_gm_prepared.csv'
CACHE_PATH  = ROOT / 'data' / 'processed' / 'gm_places_cache.json'

API_KEY    = os.getenv('GOOGLE_PLACES_API_KEY')
PLACES_URL = 'https://places.googleapis.com/v1/places:searchText'

# Full field mask — shared with stage2b so cache is reusable
FIELD_MASK = (
    'places.id,'
    'places.businessStatus,'
    'places.displayName,'
    'places.formattedAddress,'
    'places.location,'
    'places.addressComponents'
)

# Records already resolved — skip entirely
SKIP_TAGS = {'EXTRATERRITORIAL_ACTIVE'}

# ---------------------------------------------------------------------------
# GM status -> tag suffix (only these three values written into the tag)
# ---------------------------------------------------------------------------
GM_SUFFIX = {
    'OPERATIONAL':        '_GM_ACTIVE',
    'CLOSED_PERMANENTLY': '_GM_INACTIVE',
    'CLOSED_TEMPORARILY': '_GM_TEMPCLOSED',
}
GM_NOTFOUND_SUFFIX = '_GM_NOTFOUND'

# Mapping for values already present in gm_status column from SellFi export
SELLFI_STATUS_MAP = {
    'OPERATIONAL':        '_GM_ACTIVE',
    'CLOSED_PERMANENTLY': '_GM_INACTIVE',
    'CLOSED_TEMPORARILY': '_GM_TEMPCLOSED',
}


# ---------------------------------------------------------------------------
# API call
# ---------------------------------------------------------------------------

def call_places(query: str) -> dict | None:
    headers = {
        'Content-Type':     'application/json',
        'X-Goog-Api-Key':   API_KEY,
        'X-Goog-FieldMask': FIELD_MASK,
    }
    body = {
        'textQuery':      query,
        'languageCode':   'nl',
        'regionCode':     'BE',
        'maxResultCount': 1,
        'locationBias': {
            'circle': {
                'center': {'latitude': 50.85, 'longitude': 4.35},
                'radius': 150000.0,
            }
        },
    }
    try:
        r = requests.post(PLACES_URL, headers=headers, json=body, timeout=10)
        r.raise_for_status()
        places = r.json().get('places', [])
        return places[0] if places else None
    except requests.RequestException as e:
        print(f'    API error: {e}')
        return None


def lookup_gm_status(row: dict, cache: dict) -> tuple[str, str, str]:
    """
    Returns (gm_business_status, gm_suffix, gm_place_id).
    Full API result stored in cache so stage2b can reuse it.
    """
    poc_id = str(row.get('poc_id', ''))

    if poc_id in cache:
        cached = cache[poc_id]
        status = cached.get('gm_business_status', 'NOT_FOUND')
        suffix = GM_SUFFIX.get(status, GM_NOTFOUND_SUFFIX)
        return status, suffix, cached.get('gm_place_id', '')

    name   = str(row.get('venue_name', '')).strip()
    street = str(row.get('street_normalised', '')).strip()
    hn     = str(row.get('house_number_base', '')).strip()
    pc     = str(row.get('postcode', '')).strip().zfill(4)
    city   = str(row.get('city', '')).strip()

    # Query 1 — precise: name + full address
    place = call_places(f'{name} {street} {hn}, {pc} {city} Belgium'.strip())

    # Query 2 — fallback: name + postcode only
    if place is None and name:
        place = call_places(f'{name} {pc} Belgium')

    if place:
        status   = place.get('businessStatus', 'UNKNOWN')
        place_id = place.get('id', '')
        location = place.get('location', {})
        components = place.get('addressComponents', [])
        postcode_returned = next(
            (c.get('shortText', '') for c in components if 'postal_code' in c.get('types', [])),
            ''
        )
        cache[poc_id] = {
            'gm_business_status':   status,
            'gm_place_id':          place_id,
            'gm_display_name':      place.get('displayName', {}).get('text', ''),
            'gm_formatted_address': place.get('formattedAddress', ''),
            'gm_postcode':          postcode_returned,
            'gm_lat':               location.get('latitude', ''),
            'gm_lng':               location.get('longitude', ''),
        }
    else:
        status   = 'NOT_FOUND'
        place_id = ''
        cache[poc_id] = {'gm_business_status': 'NOT_FOUND', 'gm_place_id': ''}

    suffix = GM_SUFFIX.get(status, GM_NOTFOUND_SUFFIX)
    time.sleep(0.1)
    return status, suffix, place_id


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    print('=== Stage 2a — Prepare GM Status (enrich sellfi_kbo_combined_tag) ===\n')

    if not API_KEY or API_KEY == 'your_key_here':
        print('ERROR: GOOGLE_PLACES_API_KEY not set in .env')
        sys.exit(1)

    if not INPUT_PATH.exists():
        print(f'ERROR: Input not found: {INPUT_PATH}')
        sys.exit(1)

    df = pd.read_csv(INPUT_PATH, dtype=str)
    print(f'Loaded {len(df):,} records')
    print(f'Columns: {list(df.columns)}\n')

    skip_mask     = df['pipeline_tag'].isin(SKIP_TAGS)
    has_gm_status = df['gm_status'].notna() & (df['gm_status'].str.strip() != '')
    needs_api     = ~skip_mask & ~has_gm_status

    print(f'  EXTRATERRITORIAL (skipped): {skip_mask.sum():,}')
    print(f'  Has gm_status in export:    {has_gm_status.sum():,}  (no API call)')
    print(f'  Blank gm_status:            {needs_api.sum():,}  (will call Places API)')

    cache: dict = {}
    if CACHE_PATH.exists():
        cache = json.loads(CACHE_PATH.read_text(encoding='utf-8'))
        print(f'  Cache loaded:               {len(cache):,} prior lookups')

    cache_hits = sum(1 for pid in df.loc[needs_api, 'poc_id'].astype(str) if pid in cache)
    new_calls  = needs_api.sum() - cache_hits
    print(f'  Cache hits:                 {cache_hits:,}')
    print(f'  New API calls:              {new_calls:,}  (~${new_calls * 0.017:.0f})\n')

    df['gm_business_status'] = ''
    df['gm_place_id']        = ''

    # Records with existing gm_status — map directly
    for idx, row in df[has_gm_status].iterrows():
        raw    = str(row['gm_status']).strip().upper()
        suffix = SELLFI_STATUS_MAP.get(raw, GM_NOTFOUND_SUFFIX)
        df.at[idx, 'gm_business_status']      = raw
        df.at[idx, 'sellfi_kbo_combined_tag'] = str(row['sellfi_kbo_combined_tag']) + suffix

    # Records with blank gm_status — call Places API
    suffix_counts = {s: 0 for s in list(GM_SUFFIX.values()) + [GM_NOTFOUND_SUFFIX]}

    for idx, row in tqdm(df[needs_api].iterrows(), total=needs_api.sum(),
                         desc='Places lookup'):
        status, suffix, place_id = lookup_gm_status(row.to_dict(), cache)
        df.at[idx, 'gm_business_status']      = status
        df.at[idx, 'gm_place_id']             = place_id
        df.at[idx, 'sellfi_kbo_combined_tag'] = str(row['sellfi_kbo_combined_tag']) + suffix
        suffix_counts[suffix] = suffix_counts.get(suffix, 0) + 1

    CACHE_PATH.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'\nCache saved: {len(cache):,} entries -> {CACHE_PATH}')

    df.to_csv(OUTPUT_PATH, index=False, encoding='utf-8')
    print(f'Written -> {OUTPUT_PATH}')

    print('\n--- GM status suffix breakdown ---')
    labels = {
        '_GM_ACTIVE':     'Active      (OPERATIONAL)',
        '_GM_INACTIVE':   'Inactive    (CLOSED_PERMANENTLY)',
        '_GM_TEMPCLOSED': 'Tempclosed  (CLOSED_TEMPORARILY)',
        '_GM_NOTFOUND':   'Not found',
    }
    total_processed = needs_api.sum()
    for suffix, label in labels.items():
        cnt = suffix_counts.get(suffix, 0)
        pct = cnt / total_processed * 100 if total_processed else 0
        print(f'  {label:<40} {cnt:>6,}  ({pct:.1f}%)')

    print('\n--- sellfi_kbo_combined_tag sample (top 15) ---')
    for tag, cnt in df['sellfi_kbo_combined_tag'].value_counts().head(15).items():
        print(f'  {tag}: {cnt:,}')

    print('\nStage 2a complete.')


if __name__ == '__main__':
    main()
