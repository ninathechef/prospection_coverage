"""
prepare_kbo.py
Extracts and filters the KBO full dataset for the full Belgian market and
On-Trade beer-relevant NACE codes. Produces one row per physical venue.

Matching level: ESTABLISHMENT (BAET addresses) — physical venue locations.

Deduplication logic (same address → collapse if same name, keep if different name):
  - Same normalised address + same normalised name → one venue (keep highest NACE tier)
  - Same normalised address + different name → keep both (complex/co-located venues)
  - co_located_count column records how many KBO establishments were collapsed

Join chain:
  address BAET (EstablishmentNumber → physical address + venue name from denomination)
  -> activity (EstablishmentNumber, MAIN NACE, target codes)
  -> establishment (EstablishmentNumber → EnterpriseNumber)
  -> enterprise (EnterpriseNumber → status, start_date)

Source: KboOpenData full export (local ZIP already extracted)
No API calls — reads from data/raw/kbo_full/
"""

import sys
import re
import pandas as pd
from pathlib import Path
from unicodedata import normalize

sys.path.insert(0, str(Path(__file__).resolve().parent))
from utils.normalise import normalise_address, normalise_street, house_number_base as hn_base

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

KBO_DIR  = Path(__file__).resolve().parent.parent / 'data' / 'raw' / 'kbo_full'
OUT_PATH = Path(__file__).resolve().parent.parent / 'data' / 'raw' / 'kbo_belgium.csv'

# NACE tier priority for dedup (lower number = higher priority, kept when collapsing)
NACE_TIER = {
    '5630': 1, '5610': 1, '5611': 1, '5612': 1,
    '5629': 1, '5621': 1, '5622': 1,
    '5510': 2, '9311': 2, '9312': 2, '9319': 2, '9329': 2, '9200': 2,
    '9499': 3, '9001': 3, '9003': 3, '8559': 3,
}

NACE_PREFIXES = set(k for k, v in NACE_TIER.items() if v <= 2)

NACE_PREFIXES_GERMAN_COMMUNITY = set(k for k, v in NACE_TIER.items() if v == 3)
GERMAN_COMMUNITY_POSTCODE_PREFIX = '47'

# NACE version priority: prefer 2025 > 2008 > 2003
NACE_VERSION_RANK = {'2025': 0, '2008': 1, '2003': 2}

STATUS_MAP = {'AC': 'Active', 'ST': 'Stopped'}

CHUNKSIZE = 300_000


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def normalise_name(s: str) -> str:
    """Lowercase, strip accents, remove punctuation/extra spaces for name comparison."""
    if not s or pd.isna(s):
        return ''
    s = str(s).strip()
    s = normalize('NFKD', s).encode('ascii', 'ignore').decode('ascii')
    s = re.sub(r'[^a-z0-9\s]', '', s.lower())
    s = re.sub(r'\s+', ' ', s).strip()
    return s


def load_address_baet() -> pd.DataFrame:
    print('  Loading address.csv (BAET) …')
    chunks = []
    for chunk in pd.read_csv(KBO_DIR / 'address.csv', chunksize=CHUNKSIZE, dtype=str):
        chunks.append(chunk[chunk['TypeOfAddress'] == 'BAET'])
    df = pd.concat(chunks, ignore_index=True)
    print(f'    -> {len(df):,} BAET rows  |  {df["EntityNumber"].nunique():,} establishments')
    return df


def load_denomination(establishment_numbers: set) -> pd.DataFrame:
    """Load commercial names (type 003) for establishments. NL preferred, then FR, then any."""
    print('  Loading denomination.csv (type 003, establishments) …')
    chunks = []
    for chunk in pd.read_csv(KBO_DIR / 'denomination.csv', chunksize=CHUNKSIZE, dtype=str):
        mask = (
            chunk['EntityNumber'].isin(establishment_numbers) &
            (chunk['TypeOfDenomination'] == '003')
        )
        chunks.append(chunk[mask])
    df = pd.concat(chunks, ignore_index=True)
    lang_rank = {'2': 0, '1': 1, '4': 2, '3': 3, '0': 4}
    df['_lang_rank'] = df['Language'].map(lang_rank).fillna(99)
    best = (
        df.sort_values('_lang_rank')
        .drop_duplicates(subset='EntityNumber', keep='first')
        [['EntityNumber', 'Denomination']]
        .rename(columns={'EntityNumber': 'establishment_number', 'Denomination': 'venue_name'})
    )
    print(f'    -> {len(best):,} establishment names')
    return best


def load_activity_all(establishment_numbers: set) -> pd.DataFrame:
    """Load MAIN NACE activity for all establishments — no NACE filter.
    Any NACE code is included so the matching universe covers all business types.
    NACE tier is used only for dedup priority (target NACE wins at shared addresses).
    """
    print('  Loading activity.csv (MAIN, all NACE codes) …')
    chunks = []
    for chunk in pd.read_csv(KBO_DIR / 'activity.csv', chunksize=CHUNKSIZE, dtype=str):
        mask = (
            chunk['EntityNumber'].isin(establishment_numbers) &
            chunk['NaceCode'].notna() &
            chunk['Classification'].str.upper().eq('MAIN')
        )
        chunks.append(chunk[mask])
    df = pd.concat(chunks, ignore_index=True)
    print(f'    -> {len(df):,} activity rows  |  {df["EntityNumber"].nunique():,} establishments')
    return df


def load_establishment(establishment_numbers: set) -> pd.DataFrame:
    print('  Loading establishment.csv …')
    chunks = []
    for chunk in pd.read_csv(KBO_DIR / 'establishment.csv', chunksize=CHUNKSIZE, dtype=str):
        chunks.append(chunk[chunk['EstablishmentNumber'].isin(establishment_numbers)])
    df = pd.concat(chunks, ignore_index=True)
    print(f'    -> {len(df):,} establishment rows')
    return df


def load_enterprise(enterprise_numbers: set) -> pd.DataFrame:
    print('  Loading enterprise.csv …')
    chunks = []
    for chunk in pd.read_csv(KBO_DIR / 'enterprise.csv', chunksize=CHUNKSIZE, dtype=str):
        chunks.append(chunk[chunk['EnterpriseNumber'].isin(enterprise_numbers)])
    df = pd.concat(chunks, ignore_index=True)
    df['status'] = df['Status'].map(STATUS_MAP).fillna(df['Status'])
    print(f'    -> {len(df):,} enterprise rows')
    return df


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    print('=== KBO Belgium Extractor (Establishment Level, Address+Name Dedup) ===\n')

    if not KBO_DIR.exists():
        print(f'ERROR: KBO directory not found: {KBO_DIR}')
        sys.exit(1)

    # 1. BAET addresses — physical establishment locations
    addr = load_address_baet()
    all_establishments = set(addr['EntityNumber'].unique())

    german_community_establishments = set(
        addr[addr['Zipcode'].str.startswith(GERMAN_COMMUNITY_POSTCODE_PREFIX, na=False)]['EntityNumber']
    )
    print(f'  Establishments in German community (47xx): {len(german_community_establishments):,}\n')

    # 2. Activity — all NACE codes at establishment level
    activity = load_activity_all(all_establishments)
    nace_establishments = set(activity['EntityNumber'].unique())
    print()

    # 3. Establishment → EnterpriseNumber linkage
    establishment = load_establishment(nace_establishments)
    enterprise_numbers = set(establishment['EnterpriseNumber'].unique())

    # 4. Enterprise — status + start date
    enterprise = load_enterprise(enterprise_numbers)
    print()

    # 5. Denomination — commercial venue names
    names = load_denomination(nace_establishments)
    print()

    # 6. Build activity dedup: per establishment, keep most specific NACE code
    #    Tie-break: prefer 2025 version, then highest tier (T1 > T2 > T3)
    activity['_nace_len']     = activity['NaceCode'].str.len()
    activity['_nace_tier']    = activity['NaceCode'].str[:4].map(NACE_TIER).fillna(99)
    activity['_version_rank'] = activity['NaceVersion'].map(NACE_VERSION_RANK).fillna(99)
    activity_dedup = (
        activity
        .sort_values(['_nace_tier', '_version_rank', '_nace_len'],
                     ascending=[True, True, False])
        .drop_duplicates(subset='EntityNumber', keep='first')
        .drop(columns=['_nace_len', '_nace_tier', '_version_rank'])
        [['EntityNumber', 'NaceCode', 'NaceVersion']]
        .rename(columns={'NaceCode': 'nace_code', 'NaceVersion': 'nace_version'})
    )

    # 7. Best BAET address per establishment (prefer non-struck-off)
    addr['_active'] = addr['DateStrikingOff'].isna().astype(int)
    addr_best = (
        addr.sort_values('_active', ascending=False)
        .drop_duplicates(subset='EntityNumber', keep='first')
        .drop(columns='_active')
        [['EntityNumber', 'Zipcode', 'MunicipalityNL', 'MunicipalityFR',
          'StreetNL', 'StreetFR', 'HouseNumber', 'Box', 'DateStrikingOff']]
    )

    # 8. Join chain
    est_slim = establishment[['EstablishmentNumber', 'StartDate', 'EnterpriseNumber']].rename(
        columns={'EstablishmentNumber': 'EntityNumber', 'StartDate': 'establishment_start_date'}
    )
    ent_slim = enterprise[['EnterpriseNumber', 'status', 'StartDate']].rename(
        columns={'StartDate': 'enterprise_start_date'}
    )

    df = (
        activity_dedup
        .merge(est_slim,  on='EntityNumber',     how='left')
        .merge(ent_slim,  on='EnterpriseNumber', how='left')
        .merge(addr_best, on='EntityNumber',     how='left')
        .merge(names,     left_on='EntityNumber', right_on='establishment_number', how='left')
        .drop(columns='establishment_number', errors='ignore')
    )

    # 9. Standardise address columns
    df['street_name']  = df['StreetNL'].fillna(df['StreetFR']).fillna('')
    df['house_number'] = df['HouseNumber'].fillna('').astype(str)
    df['box']          = df['Box'].fillna('').astype(str)
    df['house_number_full'] = df.apply(
        lambda r: f"{r['house_number']} bus {r['box']}".strip()
        if r['box'] not in ('', 'nan') else r['house_number'], axis=1
    )
    df['postcode']               = df['Zipcode'].fillna('').str.strip().str.zfill(4)
    df['city']                   = df['MunicipalityNL'].fillna(df['MunicipalityFR']).fillna('')
    df['address_struck_off_date'] = df['DateStrikingOff'].fillna('')
    df['venue_name']             = df['venue_name'].fillna('')

    print('  Applying address normalisation …')
    df['address_normalised'] = df.apply(
        lambda r: normalise_address(r['street_name'], r['house_number_full'], r['postcode']), axis=1
    )
    df['name_normalised'] = df['venue_name'].apply(normalise_name)

    # Component-matching fields: normalised NL and FR street names, house number base int
    df['street_name_nl_norm'] = df['StreetNL'].fillna('').apply(normalise_street)
    df['street_name_fr_norm'] = df['StreetFR'].fillna('').apply(normalise_street)
    df['house_number_base']   = df['house_number'].apply(hn_base).astype('Int64')

    # 10. Deduplication: same address + same name → keep one (highest NACE tier already sorted)
    #     same address + different name → keep both
    print('  Deduplicating (address + name) …')
    pre_dedup = len(df)

    df['nace_tier'] = df['nace_code'].str[:4].map(NACE_TIER).fillna(99).astype(int)
    # 0 = active address, 1 = struck-off — active must beat struck-off at the same address
    df['_struck_off'] = (df['address_struck_off_date'].str.strip() != '').astype(int)
    df = df.sort_values(['nace_tier', '_struck_off', 'nace_version'], ascending=[True, True, True])
    df = df.drop(columns='_struck_off')

    # Dedup key: normalised address only — one venue per physical location
    df['_dedup_key'] = df['address_normalised']

    # Count co-located establishments before dropping
    dedup_counts = df.groupby('_dedup_key')['EntityNumber'].count().rename('co_located_count')
    df = df.merge(dedup_counts, on='_dedup_key', how='left')
    df = df.drop_duplicates(subset='_dedup_key', keep='first')

    post_dedup = len(df)
    print(f'    Before dedup: {pre_dedup:,}  |  After dedup: {post_dedup:,}  |  Collapsed: {pre_dedup - post_dedup:,}')
    print()

    # 11. Final output columns
    out = df[[
        'EntityNumber', 'EnterpriseNumber', 'status',
        'establishment_start_date', 'enterprise_start_date',
        'address_struck_off_date',
        'venue_name', 'street_name', 'house_number_full', 'postcode', 'city',
        'nace_code', 'nace_version', 'nace_tier',
        'address_normalised', 'name_normalised',
        'street_name_nl_norm', 'street_name_fr_norm', 'house_number_base',
        'co_located_count',
    ]].rename(columns={
        'EntityNumber':      'establishment_number',
        'EnterpriseNumber':  'enterprise_number',
        'house_number_full': 'house_number',
    })

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    out.to_csv(OUT_PATH, index=False, encoding='utf-8')
    print(f'  Written -> {OUT_PATH}')

    # 12. Summary
    active_mask  = out['status'] == 'Active'
    struck_mask  = out['address_struck_off_date'] != ''
    no_name_mask = out['venue_name'] == ''
    co_loc_mask  = out['co_located_count'] > 1

    print('\n=== SUMMARY ===')
    print(f'Total venues (universe):            {len(out):,}')
    print(f'  Active (enterprise status):       {active_mask.sum():,}  ({active_mask.mean()*100:.1f}%)')
    print(f'  Address struck off:               {struck_mask.sum():,}  ({struck_mask.mean()*100:.1f}%)')
    print(f'  Clean active:                     {(active_mask & ~struck_mask).sum():,}')
    print(f'  Without venue name:               {no_name_mask.sum():,}  ({no_name_mask.mean()*100:.1f}%)')
    print(f'  Co-located (collapsed 2+ KBO):    {co_loc_mask.sum():,}  ({co_loc_mask.mean()*100:.1f}%)')
    print(f'  Unique parent enterprises:        {out["enterprise_number"].nunique():,}')
    print()

    print('By NACE tier and prefix:')
    out['nace4'] = out['nace_code'].str[:4]
    for tier in [1, 2, 3]:
        tier_df = out[out['nace_tier'] == tier]
        print(f'  Tier {tier}: {len(tier_df):,}')
        nace_counts = tier_df.groupby('nace4').size().sort_values(ascending=False)
        for code, cnt in nace_counts.items():
            print(f'    {code}: {cnt:,}')

    print()
    print('NACE version distribution:')
    print(out['nace_version'].value_counts().to_string())

    print()
    print('Co-located venue distribution:')
    print(out['co_located_count'].value_counts().sort_index().head(8).to_string())

    print()
    print('Top 20 postcodes:')
    for pc, cnt in out.groupby('postcode').size().sort_values(ascending=False).head(20).items():
        print(f'  {pc}: {cnt:,}')


if __name__ == '__main__':
    main()
