"""
stage0_special_cases_handling.py
Load sellfi_export.csv (produced by prepare_sellfi.py from whatever SellFi upload
file is in data/raw/sellfi_full/), rename columns, add computed fields, normalise
status, filter to Belgian market, apply address normalisation, flag
address+name duplicates, and apply special-case tagging (EXTRATERRITORIAL_ACTIVE,
IMMO_EXCLUDE, IMMO_UNKNOWN).

Actual column mapping vs README spec (differences noted):
  SAP ID                       -> poc_id          (was: POC Number)
  Account Name                 -> venue_name       (was: POC Name)
  ZIP/Postal Code              -> postcode         (was: Zip/Postal Code)
  Cluster                      -> cluster          (was: POC Cluster)
  GoogleMap Status             -> gm_status         (absent in current export → null; kept for future data)
  Google Segmentation          -> gm_segmentation   (venue type label: Cafe, Bar, Restaurant…)
  Mobile Phone / Account Info  -> phone            (consolidated; all null in this export)
  City (Hitlist)               -> city             (populated for hitlist rows; blank for SellFi upload rows)

NOTE: GoogleMap Status is null in the current export. gm_status will be blank for all
records until enriched with real Google Maps data. Stage 2 will tag all current records
GM_NULL, which is correct — the field is preserved for future use
when GoogleMap Status data becomes available.

Input:  data/raw/sellfi_full/sellfi_export.csv  (produced by prepare_sellfi.py)
Output: data/processed/stage0_special_cases.csv
Cost:   Free
"""

import sys
import pandas as pd
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from utils.normalise import normalise_address, normalise_street, house_number_base as hn_base

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

INPUT_PATH = Path(__file__).resolve().parent.parent / 'data' / 'raw' / 'sellfi_full' / 'sellfi_export.csv'
OUTPUT_PATH = Path(__file__).resolve().parent.parent / 'data' / 'processed' / 'stage0_special_cases.csv'

# Actual column names in sellfi_export.csv -> pipeline standard names
COLUMN_RENAME = {
    'SAP ID':                      'poc_id',
    'Account Name':                'venue_name',
    'Country':                     'country',
    'ZIP/Postal Code':             'postcode',
    'Street Name':                 'street_name',
    'House Number':                'house_number',
    'Cluster':                     'cluster',
    'Account Type':                'account_type',
    'Status':                      'sellfi_status_raw',
    'Contract Type':               'contract_type',
    'GoogleMap Status':            'gm_status',
    # aliases: different header names across SellFi export versions —
    # silently mapped if present; never warned as missing (prepare_sellfi.py
    # normalises these to the canonical name before writing sellfi_export.csv)
    'Google Map Operational Status': 'gm_status',
    'Google Maps Status':            'gm_status',
    'Google Segmentation':           'gm_segmentation',
    'Geolocation (Latitude)':        'lat',
    'Geolocation (Longitude)':       'lng',
    # phone columns — exports split into three variants
    'Mobile Phone':                'phone_mobile',
    'Mobile Phone (Account Info)': 'phone_account',
    'Mobile Phone (Contact Info)': 'phone_contact',
    # volume signal — column name TBC once enriched export is provided
    'Vol Last 6M':                 'vol_last_6mo',
    'Volume Last 6 Months':        'vol_last_6mo',
    'Vol_Last_6M':                 'vol_last_6mo',
}

# Only these columns trigger a WARNING if absent — everything else is optional
REQUIRED_COLUMNS = {
    'SAP ID', 'Account Name', 'Country', 'ZIP/Postal Code',
    'Street Name', 'House Number', 'Cluster', 'Status', 'Account Type',
}

# ---------------------------------------------------------------------------
# Extraterritorial whitelist — SAP IDs of venues on sovereign extraterritorial
# land (NATO HQ Brussels / 1110, SHAPE Mons / 7010, EU institutions / 1044-1048).
# Belgian law and KBO have no jurisdiction here; these venues will NEVER appear
# in KBO regardless of NACE codes. They are real, active, beer-buying accounts
# and must not be counted as whitespace or pipeline failures.
# Tag: EXTRATERRITORIAL_ACTIVE — routed to Confirmed Active, excluded from
# KBO_MISSING count. Maintain this list manually; it is stable.
# ---------------------------------------------------------------------------
EXTRATERRITORIAL_POC_IDS = {
    # NATO HQ Brussels (postcode 1110)
    '29083423',  # NC3A (EF)
    '29004205',  # NATO HQ - NHQC3S-FRONT OFFICE
    '29071753',  # OTAN BAR BOWLING
    '29142504',  # OTAN CENTRE PERSONNEL TANK (EF)
    '29054819',  # OTAN CENTRE PERSONNEL (EF)
    '29001118',  # NORWEGIAN REPRESENTAT TO NATO
    # SHAPE military base Mons (postcode 7010)
    '29833252',  # SHAPE CINEMA (EF)
    '40155143',  # MESS CONTINENTAL (SOFT)
    '40151648',  # SHAPE RENDEZ-VOUS (EF) SOFT
    '40151647',  # SHAPE PIZZA BOWLING (EF) SOFT
    '40151646',  # SHAPE CLUB 903 (EF) SOFT
    '40151645',  # SILVER SPOON (EF) SOFT
    '40152153',  # SHAPE NIGHT CLUB (EF) SOFT
    '40152147',  # SHAPE NIGHT CLUB (EF) BIERES
    '29750102',  # SHAPE TOBE
    '29059252',  # SHAPE RATION ITEMS (EF)
    '29066890',  # SHAPE RENDEZ-VOUS (EF)
    '29012276',  # SHAPE BAR CANADIEN (EF)
    '29059388',  # SHAPE PIZZA BOWL (EF)
    '29059262',  # SHAPE CLUB BLOC 903 (EF)
    '29062603',  # SHAPE SILVER SPOON (EF)
    '29060412',  # SHAPE MESS CONTINENTAL (EF)
    '29992489',  # ADRIA LAND
    '29066911',  # SHAPE GARAGE BAR
    '29066884',  # MAINBULDING CAFETARIA BLOC 102
    '40151882',  # SHAPE CINEMA (EF) SOFT
    # EU institutions Brussels (postcodes 1044, 1048)
    '29001399',  # RTBF (postcode 1044)
    '29091638',  # CONSEIL DE L'UNION EUROPEENNE (postcode 1048)
}

def classify_contract(contract_type) -> str:
    if pd.isna(contract_type) or str(contract_type).strip() == '':
        return 'UNKNOWN'
    ct = str(contract_type).strip().lower()
    if ct == 'competitor owned' or ct.startswith('immo'):
        return 'CONTRACT_CONSTRAIN'
    return 'OTHERS'


STATUS_NORMALISE = {
    'Open':               'ACTIVE',
    'In creation':        'ACTIVE',
    'Closed':             'INACTIVE',
    'Temp Closed':        'TEMP_CLOSED',
    'Temporarily closed': 'TEMP_CLOSED',   # actual value in export
    'Stop Activity':      'INACTIVE',
    'Stop activity':      'INACTIVE',       # actual value in export (lowercase a)
}


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    print('=== Stage 0 — Load, Normalise + Special Cases ===\n')

    if not INPUT_PATH.exists():
        print(f'ERROR: SellFi export not found at {INPUT_PATH}')
        sys.exit(1)

    # 1. Load CSV (produced by prepare_sellfi.py — already deduped)
    df = pd.read_csv(INPUT_PATH, dtype=str, encoding='utf-8-sig')
    print(f'Loaded {len(df):,} rows from {INPUT_PATH.name}')

    # 3. Rename columns — warn only for truly required columns
    missing_required = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing_required:
        print(f'WARNING: Required columns not found — pipeline may fail: {missing_required}')
    df = df.rename(columns=COLUMN_RENAME)

    # 4. Add / consolidate columns
    # city: merge City (Hitlist) for hitlist-appended rows; SellFi upload rows have no city column
    if 'City (Hitlist)' in df.columns:
        df['city'] = df['City (Hitlist)'].fillna('')
    else:
        df['city'] = ''

    # gm_status: mapped from GoogleMap Status — absent in current export so will be NaN.
    # Kept for future data — Stage 2 reads this field directly.
    if 'gm_status' not in df.columns:
        df['gm_status'] = ''

    # phone: consolidate three source columns (any may be absent), then drop them
    phone_cols = [c for c in ['phone_account', 'phone_contact', 'phone_mobile'] if c in df.columns]
    if phone_cols:
        df['phone'] = df[phone_cols[0]]
        for col in phone_cols[1:]:
            df['phone'] = df['phone'].fillna(df[col])
    else:
        df['phone'] = ''

    # vol_last_6mo: hectolitres sold last 6 months — used for stale record detection.
    # Blank when the SellFi export predates the volume field; will be populated once
    # the enriched export is provided.
    if 'vol_last_6mo' not in df.columns:
        df['vol_last_6mo'] = ''

    # 5. Add pipeline computed columns
    df['market'] = df['country'].str.upper().map(
        {'BELGIUM': 'BE', 'NETHERLANDS': 'NL'}
    ).fillna('OTHER')
    df['pipeline_tag'] = ''
    df['review_flag'] = False
    df['confidence_score'] = None

    # 6. Normalise sellfi_status
    unmapped = df['sellfi_status_raw'].dropna().unique()
    unmapped = [s for s in unmapped if s not in STATUS_NORMALISE]
    if unmapped:
        print(f'WARNING: Unmapped status values (tagged UNKNOWN): {unmapped}')

    df['sellfi_status'] = df['sellfi_status_raw'].map(STATUS_NORMALISE).fillna('UNKNOWN')

    # 7. Normalise postcode to string, strip whitespace
    df['postcode'] = df['postcode'].fillna('').astype(str).str.strip()

    # 8. Filter to Belgian market only
    before = len(df)
    df = df[df['market'] == 'BE'].copy()
    after = len(df)
    print(f'Filtered to Belgian market (BE): {before:,} -> {after:,} records')

    if after == 0:
        print('ERROR: No Belgian records found. Check the Country column values.')
        sys.exit(1)

    # 9. Address normalisation — create matching keys
    df['address_normalised'] = df.apply(
        lambda r: normalise_address(
            str(r['street_name']) if pd.notna(r['street_name']) else '',
            str(r['house_number']) if pd.notna(r['house_number']) else '',
            str(r['postcode']),
        ),
        axis=1,
    )
    # Component matching fields used by Stage 3
    df['street_normalised']  = df['street_name'].fillna('').apply(
        lambda s: normalise_street(str(s))
    )
    df['house_number_base']  = df['house_number'].fillna('').apply(
        lambda h: hn_base(str(h))
    )

    # 9b. Special cases — EXTRATERRITORIAL_ACTIVE: known accounts on NATO/EU land
    #     that will never appear in KBO.
    extra_mask = df['poc_id'].astype(str).isin(EXTRATERRITORIAL_POC_IDS)
    df.loc[extra_mask, 'pipeline_tag'] = 'EXTRATERRITORIAL_ACTIVE'
    extra_count = extra_mask.sum()
    if extra_count:
        print(f'  EXTRATERRITORIAL_ACTIVE: {extra_count:,} records (NATO/EU — exempt from KBO check).')

    # 9c. IMMO screening — contract_type containing "immo" => IMMO_EXCLUDE;
    #     blank contract_type => IMMO_UNKNOWN (review_flag=True); otherwise NOT_IMMO.
    #     Only applied to records not already tagged (EXTRATERRITORIAL_ACTIVE is preserved).
    mask_untagged = df['pipeline_tag'].isna() | (df['pipeline_tag'].str.strip() == '')
    contract_tag = df['contract_type'].apply(classify_contract)
    df.loc[mask_untagged, 'pipeline_tag'] = contract_tag[mask_untagged]
    df.loc[df['pipeline_tag'] == 'UNKNOWN', 'review_flag'] = True
    for tag in ('CONTRACT_CONSTRAIN', 'UNKNOWN', 'OTHERS'):
        cnt = (df['pipeline_tag'] == tag).sum()
        print(f'  {tag}: {cnt:,}')

    # 9d. Flag address + name duplicates for rep review
    #     (do NOT auto-drop — multiple real venues can share a building address)
    addr_name_key = (
        df['address_normalised'] + '|' +
        df['venue_name'].fillna('').str.lower().str.strip()
    )
    df['possible_duplicate'] = addr_name_key.duplicated(keep=False)
    dup_count = df['possible_duplicate'].sum()
    if dup_count:
        print(f'  WARNING: {dup_count:,} records share the same normalised address + venue name '
              f'with at least one other record — flagged as possible_duplicate=True for rep review.')
    else:
        print('  No address+name duplicates found.')

    # 10a. Log status_raw breakdown before column selection drops it
    print('\nBy sellfi_status_raw (original):')
    for status, cnt in df['sellfi_status_raw'].fillna('(blank)').value_counts().items():
        print(f'  {status}: {cnt:,}')

    # 10. Select and order output columns — drop redundant/intermediate fields:
    #   - phone_account / phone_contact / phone_mobile  (consolidated into phone)
    #   - gm_segmentation  (venue type label, not used in pipeline logic)
    #   - country          (redundant — market is the normalised version)
    #   - City (Hitlist)   (merged into city)
    OUTPUT_COLS = [
        'poc_id', 'venue_name', 'market', 'postcode', 'street_name', 'house_number', 'city',
        'cluster', 'account_type', 'sellfi_status',
        'contract_type', 'gm_status', 'lat', 'lng', 'phone', 'vol_last_6mo',
        'pipeline_tag', 'review_flag', 'confidence_score', 'address_normalised',
        'street_normalised', 'house_number_base',
        'possible_duplicate',
    ]
    # Only keep columns that actually exist (guards against schema variation)
    df = df[[c for c in OUTPUT_COLS if c in df.columns]]

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(OUTPUT_PATH, index=False, encoding='utf-8')
    print(f'\nWritten -> {OUTPUT_PATH}')

    # 11. Log counts
    print('\n--- Record counts ---')
    print(f'Total Belgian records:  {len(df):,}')

    print('\nBy market:')
    for market, cnt in df['market'].value_counts().items():
        print(f'  {market}: {cnt:,}')

    print('\nBy sellfi_status (normalised):')
    for status, cnt in df['sellfi_status'].value_counts().items():
        print(f'  {status}: {cnt:,}')

    print('\nTop 20 postcodes by record count:')
    for pc, cnt in df['postcode'].value_counts().head(20).items():
        print(f'  {pc}: {cnt:,}')

    missing_coords = df['lat'].isna().sum()
    missing_addr = (df['street_name'].isna() | (df['street_name'].str.strip() == '')).sum()
    print(f'\nRecords missing coordinates: {missing_coords:,}')
    print(f'Records missing street name: {missing_addr:,}')
    print('\nStage 0 complete.')


if __name__ == '__main__':
    main()
