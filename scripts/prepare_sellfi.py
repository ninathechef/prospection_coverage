"""
prepare_sellfi.py
Loads the SellFi raw export from data/raw/sellfi_full/, enriches it with the
Prospection Leads Hitlist, and writes sellfi_export.csv ready for Stage 0.

The script accepts any single .xlsx or .csv file placed in data/raw/sellfi_full/
(excluding sellfi_export.csv itself). The filename does not matter — whatever
file is in that folder is treated as the SellFi upload. If more than one
qualifying file is found an error is raised listing the candidates so you can
remove the stale one.

Enrichment rules:
  1. Match on POC Number (hitlist) = SAP ID (sellfi upload).
  2. Where Prospection Lead Type = "Competitor Owned":
       set Contract Type = "Competitor Owned" on matched row.
  3. Other Lead Type values ("With ABI history", "With no ABI history"):
       leave Contract Type blank.
  4. Hitlist rows with no matching SAP ID in the upload:
       append as new rows, mapping available columns.
       Contract Type set to "Competitor Owned" only if Lead Type = "Competitor Owned".

Column mapping hitlist -> SellFi upload schema:
  POC Number          -> SAP ID
  POC Name            -> Account Name
  Zip Code            -> ZIP/Postal Code
  City                -> City (Hitlist)
  POC Address         -> Street Name  (combined address string, blank for most new rows)
  POC Status (SellFi) -> Status
  Prospection Lead Type -> Contract Type  (only "Competitor Owned" value carried over)

Output: data/raw/sellfi_full/sellfi_export.csv
"""

import sys
import re
import zipfile
import pandas as pd
from pathlib import Path

SELLFI_DIR   = Path(__file__).resolve().parent.parent / 'data' / 'raw' / 'sellfi_full'
HITLIST_PATH = Path(__file__).resolve().parent.parent / 'data' / 'raw' / 'prospect_full' / 'Prospection Leads Hitlist (4).xlsx'
OUT_PATH     = SELLFI_DIR / 'sellfi_export.csv'
QUARANTINE_PATH = Path(__file__).resolve().parent.parent / 'data' / 'processed' / 'null_id_quarantine.csv'

COMPETITOR_OWNED = 'Competitor Owned'

# Status priority for SAP ID deduplication: lower rank = preferred row
STATUS_PRIORITY = {
    'Open':               0,
    'In creation':        1,
    'Temporarily closed': 2,
    'Temp Closed':        2,
    'Stop activity':      3,
    'Stop Activity':      3,
    'Closed':             4,
}


def find_sellfi_upload(folder: Path) -> Path:
    """
    Return the single SellFi upload file in *folder*.
    Accepts any .xlsx, .csv, or .zip file, excluding sellfi_export.csv
    (the pipeline output file).
    Raises SystemExit with a clear message if zero or more than one file found.
    """
    candidates = [
        f for f in folder.iterdir()
        if f.is_file()
        and f.suffix.lower() in ('.xlsx', '.csv', '.zip')
        and f.name.lower() != 'sellfi_export.csv'
    ]
    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) == 0:
        print(
            f'ERROR: No SellFi upload file found in {folder}\n'
            f'Place your SellFi export (.xlsx, .csv, or .zip) in that folder and re-run.'
        )
        sys.exit(1)
    # More than one candidate — ask the user to resolve
    names = '\n  '.join(f.name for f in candidates)
    print(
        f'ERROR: Multiple SellFi upload files found in {folder}:\n  {names}\n'
        f'Remove all but the current export and re-run.'
    )
    sys.exit(1)


def load_sellfi(path: Path) -> pd.DataFrame:
    """
    Load a SellFi upload file regardless of format (.xlsx, .csv, or .zip).
    For .zip files the archive must contain exactly one .xlsx or .csv file.
    """
    suffix = path.suffix.lower()
    if suffix == '.xlsx':
        return pd.read_excel(path, dtype=str)
    if suffix == '.csv':
        return pd.read_csv(path, dtype=str, encoding='utf-8-sig')
    if suffix == '.zip':
        with zipfile.ZipFile(path) as z:
            inner = [n for n in z.namelist()
                     if n.lower().endswith('.xlsx') or n.lower().endswith('.csv')]
            if len(inner) == 0:
                print(f'ERROR: No .xlsx or .csv file found inside {path.name}')
                sys.exit(1)
            if len(inner) > 1:
                print(f'ERROR: Multiple files inside {path.name}: {inner}\n'
                      f'Zip must contain exactly one .xlsx or .csv.')
                sys.exit(1)
            inner_name = inner[0]
            print(f'  Extracting {inner_name} from {path.name} ...')
            with z.open(inner_name) as f:
                if inner_name.lower().endswith('.xlsx'):
                    return pd.read_excel(f, dtype=str)
                return pd.read_csv(f, dtype=str, encoding='utf-8-sig')
    print(f'ERROR: Unsupported file type: {path.suffix}')
    sys.exit(1)


# Column aliases: normalise any known variant names to the canonical schema
# before processing. Add new mappings here when SellFi exports change headers.
COLUMN_ALIASES = {
    'Google Map Operational Status': 'GoogleMap Status',
    'Google Maps Status':            'GoogleMap Status',
}


def normalise_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Rename any known column aliases to the canonical names."""
    return df.rename(columns={k: v for k, v in COLUMN_ALIASES.items() if k in df.columns})


def split_address(addr):
    """Split a combined address string into (street, house_number)."""
    if not addr or pd.isna(addr):
        return '', ''
    addr = str(addr).strip()
    m = re.search(r'^(.*?)\s+(\d+\S*)$', addr)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return addr, ''


def main():
    print('=== prepare_sellfi.py — Enrich + Convert to CSV ===\n')

    # ------------------------------------------------------------------
    # 1. Locate and load the SellFi upload file
    # ------------------------------------------------------------------
    upload_path = find_sellfi_upload(SELLFI_DIR)
    print(f'Found SellFi upload: {upload_path.name}')
    sellfi = load_sellfi(upload_path)
    sellfi = normalise_columns(sellfi)
    before = len(sellfi)

    # Pass 1: drop exact-row clones
    sellfi = sellfi.drop_duplicates()
    print(f'  {before:,} rows -> {len(sellfi):,} after exact-row deduplication')

    # Standardise SAP ID for matching
    sellfi['SAP ID'] = sellfi['SAP ID'].fillna('').str.strip()

    # Pass 2: quarantine rows with no SAP ID
    null_id_rows = sellfi[sellfi['SAP ID'] == ''].copy()
    sellfi = sellfi[sellfi['SAP ID'] != ''].copy()
    if len(null_id_rows):
        QUARANTINE_PATH.parent.mkdir(parents=True, exist_ok=True)
        null_id_rows.to_csv(QUARANTINE_PATH, index=False, encoding='utf-8-sig')
        print(f'  WARNING: {len(null_id_rows):,} rows with null/empty SAP ID quarantined '
              f'-> {QUARANTINE_PATH.name}')
    else:
        print('  No null SAP ID rows found.')

    # Pass 3: deduplicate on SAP ID — keep the most active/current row per venue
    dup_sap = sellfi['SAP ID'].duplicated(keep=False).sum()
    if dup_sap:
        print(f'  WARNING: {dup_sap:,} rows share a duplicate SAP ID — keeping highest-priority status per ID')
        sellfi['_status_rank'] = sellfi['Status'].map(STATUS_PRIORITY).fillna(99)
        sellfi = (sellfi
                  .sort_values('_status_rank')
                  .drop_duplicates(subset=['SAP ID'], keep='first')
                  .drop(columns=['_status_rank']))
        print(f'  After SAP ID deduplication: {len(sellfi):,} rows remain')
    else:
        print('  No duplicate SAP IDs found.')

    # ------------------------------------------------------------------
    # 2. Load hitlist
    # ------------------------------------------------------------------
    print('\nLoading Prospection Leads Hitlist.xlsx ...')
    hitlist = pd.read_excel(HITLIST_PATH, dtype=str)
    hitlist['POC Number'] = hitlist['POC Number'].fillna('').str.strip()
    print(f'  {len(hitlist):,} hitlist rows')

    # ------------------------------------------------------------------
    # 3. Enrich matched rows: set Contract Type from Prospection Lead Type
    # ------------------------------------------------------------------
    hitlist_matched = hitlist[hitlist['POC Number'].isin(set(sellfi['SAP ID']))][
        ['POC Number', 'Prospection Lead Type']
    ].drop_duplicates('POC Number')

    lead_type_map = hitlist_matched.set_index('POC Number')['Prospection Lead Type'].to_dict()
    sellfi.loc[sellfi['SAP ID'].isin(lead_type_map), 'Contract Type'] = (
        sellfi.loc[sellfi['SAP ID'].isin(lead_type_map), 'SAP ID'].map(lead_type_map)
    )

    comp_matched = [k for k, v in lead_type_map.items() if v == COMPETITOR_OWNED]

    # All rows that appear in the hitlist (matched) override Account Type to "Prospects"
    hitlist_ids = set(hitlist['POC Number'])
    matched_ids = hitlist_ids & set(sellfi['SAP ID'])
    sellfi.loc[sellfi['SAP ID'].isin(matched_ids), 'Account Type'] = 'Prospects'
    print(f'\nEnriched {len(lead_type_map):,} matched rows with Contract Type from hitlist')
    for val, cnt in hitlist_matched['Prospection Lead Type'].value_counts().items():
        print(f'  {val}: {cnt:,}')
    print(f'Overrode Account Type = "Prospects" on {len(matched_ids):,} matched hitlist rows')

    # Ensure GoogleMap Status column exists (null now, populated in future exports)
    if 'GoogleMap Status' not in sellfi.columns:
        sellfi['GoogleMap Status'] = ''

    # ------------------------------------------------------------------
    # 4. Build new rows from hitlist-only records
    # ------------------------------------------------------------------
    sellfi_ids = set(sellfi['SAP ID'])
    new_rows_hl = hitlist[~hitlist['POC Number'].isin(sellfi_ids)].copy()
    print(f'Hitlist-only rows (not in SellFi upload): {len(new_rows_hl):,}')

    addresses = new_rows_hl['POC Address'].fillna('').apply(split_address)
    street_names  = addresses.apply(lambda x: x[0])
    house_numbers = addresses.apply(lambda x: x[1])

    # Map hitlist columns -> SellFi upload schema
    new_rows = pd.DataFrame()
    new_rows['SAP ID']                      = new_rows_hl['POC Number']
    new_rows['Account Name']                = new_rows_hl['POC Name']
    new_rows['Country']                     = 'BELGIUM'
    new_rows['ZIP/Postal Code']             = new_rows_hl['Zip Code'].fillna('')
    new_rows['Street Name']                 = street_names
    new_rows['House Number']                = house_numbers
    new_rows['Cluster']                     = ''
    new_rows['Account Type']                = 'Prospects'
    new_rows['Status']                      = new_rows_hl['POC Status (SellFi)'].fillna('')
    new_rows['Contract Type']               = new_rows_hl['Prospection Lead Type'].fillna('')
    new_rows['GoogleMap Status']             = ''
    new_rows['Google Segmentation']         = ''
    new_rows['Geolocation (Latitude)']      = ''
    new_rows['Geolocation (Longitude)']     = ''
    new_rows['Mobile Phone (Account Info)'] = ''
    new_rows['Mobile Phone (Contact Info)'] = ''
    new_rows['Mobile Phone']                = ''
    new_rows['City (Hitlist)']              = new_rows_hl['City'].fillna('')

    # Align City (Hitlist) column in the SellFi upload too
    if 'City (Hitlist)' not in sellfi.columns:
        sellfi['City (Hitlist)'] = ''

    for val, cnt in new_rows['Contract Type'].replace('', '(blank)').value_counts().items():
        print(f'  {val}: {cnt:,}')

    # ------------------------------------------------------------------
    # 5. Concatenate and write CSV
    # ------------------------------------------------------------------
    combined = pd.concat([sellfi, new_rows], ignore_index=True)
    combined.to_csv(OUT_PATH, index=False, encoding='utf-8-sig')
    print(f'\nWritten -> {OUT_PATH}')

    # ------------------------------------------------------------------
    # 6. Summary
    # ------------------------------------------------------------------
    print('\n=== SUMMARY ===')
    print(f'SellFi upload rows (deduped):    {len(sellfi):,}  (source: {upload_path.name})')
    print(f'New rows from hitlist:           {len(new_rows):,}')
    print(f'Total rows in sellfi_export.csv: {len(combined):,}')
    print()
    print('Contract Type breakdown (full file):')
    for val, cnt in combined['Contract Type'].fillna('(blank)').value_counts(dropna=False).items():
        print(f'  {val}: {cnt:,}')
    print()
    print('Status breakdown (full file):')
    for val, cnt in combined['Status'].fillna('(blank)').value_counts(dropna=False).items():
        print(f'  {val}: {cnt:,}')


if __name__ == '__main__':
    main()
