"""
stage2b_gm_fetch.py
Call Google Places API for both input datasets and save ALL raw returns.

  Dataset A — stage1_kbo_matched.csv
      All records except EXTRATERRITORIAL_ACTIVE.
      (All gm_status values are blank in the current export.)
      If stage2a_prepare_gm.py ran first, most/all results will already
      be in the cache — this stage will cost nothing extra.

  Dataset B — stage1_kbo_prospects.csv
      All 145,964 records (KBO businesses not in SellFi — no GM data by definition).

Re-running is safe: results cached by record ID in gm_places_cache.json.
Cache is shared with stage2a — poc_id keys are the same.

Inputs:  data/processed/stage1_kbo_matched.csv
         data/processed/stage1_kbo_prospects.csv
Outputs: data/processed/gm_places_raw_matched.csv
         data/processed/gm_places_raw_prospects.csv
Cache:   data/processed/gm_places_cache.json   (shared with stage2a)
Cost:    ~$0.017 per uncached call
         (matched records already cached by stage2a — prospects are new ~$2,481)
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

MATCHED_PATH   = ROOT / 'data' / 'processed' / 'stage1_kbo_matched.csv'
PROSPECTS_PATH = ROOT / 'data' / 'processed' / 'stage1_kbo_prospects.csv'
OUT_MATCHED    = ROOT / 'data' / 'processed' / 'gm_places_raw_matched.csv'
OUT_PROSPECTS  = ROOT / 'data' / 'processed' / 'gm_places_raw_prospects.csv'
CACHE_PATH     = ROOT / 'data' / 'processed' / 'gm_places_cache.json'

API_KEY    = os.getenv('GOOGLE_PLACES_API_KEY')
PLACES_URL = 'https://places.googleapis.com/v1/places:searchText'
FIELD_MASK = (
    'places.id,'
    'places.businessStatus,'
    'places.displayName,'
    'places.formattedAddress,'
    'places.location,'
    'places.addressComponents'
)

# Skip these pipeline_tags for the matched dataset
SKIP_TAGS = {'EXTRATERRITORIAL_ACTIVE'}


# ---------------------------------------------------------------------------
# API helpers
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


def extract_postcode(address_components: list) -> str:
    for comp in address_components:
        if 'postal_code' in comp.get('types', []):
            return comp.get('shortText', '')
    return ''


def build_raw_result(record_id: str, place: dict | None) -> dict:
    """Flatten a Places API response. No filtering — all fields preserved."""
    if place is None:
        return {
            'record_id':            record_id,
            'gm_place_id':          '',
            'gm_business_status':   'NOT_FOUND',
            'gm_display_name':      '',
            'gm_formatted_address': '',
            'gm_postcode':          '',
            'gm_lat':               '',
            'gm_lng':               '',
        }
    location   = place.get('location', {})
    components = place.get('addressComponents', [])
    return {
        'record_id':            record_id,
        'gm_place_id':          place.get('id', ''),
        'gm_business_status':   place.get('businessStatus', 'UNKNOWN'),
        'gm_display_name':      place.get('displayName', {}).get('text', ''),
        'gm_formatted_address': place.get('formattedAddress', ''),
        'gm_postcode':          extract_postcode(components),
        'gm_lat':               location.get('latitude', ''),
        'gm_lng':               location.get('longitude', ''),
    }


def fetch_one(record_id: str, name: str, street: str, hn: str,
              pc: str, city: str, cache: dict) -> dict:
    """Two-query waterfall. Returns cached result if available."""
    if record_id in cache:
        cached = cache[record_id]
        # Cached entries from stage2a may have keys — normalise to raw result format
        return {
            'record_id':            record_id,
            'gm_place_id':          cached.get('gm_place_id', ''),
            'gm_business_status':   cached.get('gm_business_status', 'NOT_FOUND'),
            'gm_display_name':      cached.get('gm_display_name', ''),
            'gm_formatted_address': cached.get('gm_formatted_address', ''),
            'gm_postcode':          cached.get('gm_postcode', ''),
            'gm_lat':               cached.get('gm_lat', ''),
            'gm_lng':               cached.get('gm_lng', ''),
        }

    # Query 1 — precise
    place = call_places(f'{name} {street} {hn}, {pc} {city} Belgium'.strip())

    # Query 2 — fallback
    if place is None and name:
        place = call_places(f'{name} {pc} Belgium')

    result = build_raw_result(record_id, place)

    # Store full result in cache for reuse
    cache[record_id] = {k: v for k, v in result.items() if k != 'record_id'}
    time.sleep(0.1)
    return result


# ---------------------------------------------------------------------------
# Per-dataset fetch
# ---------------------------------------------------------------------------

def fetch_dataset(df: pd.DataFrame, id_col: str,
                  street_col: str, label: str, cache: dict) -> list[dict]:
    rows      = []
    new_calls = 0

    for _, row in tqdm(df.iterrows(), total=len(df), desc=f'Fetching {label}'):
        record_id = str(row.get(id_col, ''))
        name      = str(row.get('venue_name', '')).strip()
        street    = str(row.get(street_col, '')).strip()
        hn        = str(row.get('house_number_base', '')).strip()
        pc        = str(row.get('postcode', '')).strip().zfill(4)
        city      = str(row.get('city', '')).strip()

        cached = record_id in cache
        result = fetch_one(record_id, name, street, hn, pc, city, cache)
        if not cached:
            new_calls += 1
        rows.append(result)

    print(f'  {label}: {new_calls:,} new API calls  |  {len(df) - new_calls:,} from cache')
    return rows


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    print('=== Stage 2b — Google Places Fetch ===\n')

    if not API_KEY or API_KEY == 'your_key_here':
        print('ERROR: GOOGLE_PLACES_API_KEY not set in .env')
        sys.exit(1)

    for p in [MATCHED_PATH, PROSPECTS_PATH]:
        if not p.exists():
            print(f'ERROR: Input not found: {p}')
            sys.exit(1)

    matched   = pd.read_csv(MATCHED_PATH,   dtype=str)
    prospects = pd.read_csv(PROSPECTS_PATH, dtype=str)

    # Dataset A — exclude EXTRATERRITORIAL_ACTIVE
    matched_subset = matched[~matched['pipeline_tag'].isin(SKIP_TAGS)].copy()
    skipped        = len(matched) - len(matched_subset)

    print(f'stage1_kbo_matched.csv:   {len(matched):,} total  '
          f'|  {len(matched_subset):,} to fetch  |  {skipped:,} skipped (EXTRATERRITORIAL)')
    print(f'stage1_kbo_prospects.csv: {len(prospects):,} total (all will fetch)')

    total = len(matched_subset) + len(prospects)
    print(f'\nTotal records: {total:,}  (~${total * 0.017:.0f} if all uncached)\n')

    cache: dict = {}
    if CACHE_PATH.exists():
        cache = json.loads(CACHE_PATH.read_text(encoding='utf-8'))
        print(f'Cache loaded: {len(cache):,} prior lookups '
              f'(stage2a results included if run first)\n')

    # Fetch — matched uses poc_id and street_normalised
    matched_results = fetch_dataset(
        matched_subset, id_col='poc_id',
        street_col='street_normalised', label='matched', cache=cache,
    )

    # Fetch — prospects use establishment_number and street_name_nl_norm
    prospect_results = fetch_dataset(
        prospects, id_col='establishment_number',
        street_col='street_name_nl_norm', label='prospects', cache=cache,
    )

    CACHE_PATH.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'\nCache saved: {len(cache):,} total entries -> {CACHE_PATH}')

    pd.DataFrame(matched_results).to_csv(OUT_MATCHED,    index=False, encoding='utf-8')
    pd.DataFrame(prospect_results).to_csv(OUT_PROSPECTS, index=False, encoding='utf-8')
    print(f'Written -> {OUT_MATCHED}  ({len(matched_results):,} rows)')
    print(f'Written -> {OUT_PROSPECTS}  ({len(prospect_results):,} rows)')

    from collections import Counter
    for label, results in [('matched', matched_results), ('prospects', prospect_results)]:
        counts = Counter(r['gm_business_status'] for r in results)
        print(f'\n  {label} gm_business_status:')
        for status, cnt in counts.most_common():
            print(f'    {status}: {cnt:,}')

    print('\nStage 2b complete. Run stage2c_gm_match.py next.')


if __name__ == '__main__':
    main()
