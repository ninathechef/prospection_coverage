# Belgium Pilot — Prospect Validation Pipeline
### README 

> **What this is:** A local Python pipeline that validates prospect data quality for the Belgian market. It cross-matches SellFi records against KBO (Belgian business registry) and Google Maps Places API, tags every record with a combined status, and produces three output lists.
>
> **Who runs this:** You, locally.
> **Language:** Python 3.10+
> **Cost to run:** ~$0 for records with existing GM data in the export; ~$0.017 per Google Places API call for records without it. Run `simulate_stage2_gm.py` to test the full pipeline without spending any API credits.

---

## Table of Contents

1. [Project Goal](#1-project-goal)
2. [Prerequisites](#2-prerequisites)
3. [Project Structure](#3-project-structure)
4. [Data Inputs You Need to Prepare](#4-data-inputs-you-need-to-prepare)
5. [Pipeline Stages — Exact Logic](#5-pipeline-stages--exact-logic)
6. [Matching Technique — How It Works](#6-matching-technique--how-it-works)
7. [Combined Tag System](#7-combined-tag-system)
8. [Output Specifications](#8-output-specifications)
9. [How to Run](#9-how-to-run)
10. [API Keys and Credentials](#10-api-keys-and-credentials)
11. [Known Limitations](#11-known-limitations)

---

## 1. Project Goal

The Belgium pilot validates the prospect data quality for the full Belgian market. It answers three questions using KBO and Google Maps:

1. **Stale record count** — How many SellFi records are closed venues still marked active, inflating our metrics? (Archive Queue)
2. **Net-new prospect count** — How many active venues in KBO have never been in SellFi? (Import Batch)
3. **Rep review count** — How many KBO prospects need a human check before action? (Review List)

**The stakeholder narrative the pipeline produces:**
> *"In Belgium, we processed **[total]** on-trade records against KBO and Google Maps.
> We identified **[stale count]** stale records (**[stale %]**) showing closed venues as active.
> We found **[prospect count]** net-new prospects confirmed active by both KBO and GM —
> ready for import into SellFi at zero incremental cost.
> The remaining **[review count]** records require rep review before action."*

---

## 2. Prerequisites

### Python version
Python 3.10 or higher.

### Install dependencies
```
pandas>=2.0.0
rapidfuzz>=3.0.0
requests>=2.31.0
openpyxl>=3.1.0
python-dotenv>=1.0.0
tqdm>=4.65.0
unidecode>=1.3.6
pgeocode>=0.4.0
```

Install with:
```bash
pip install -r requirements.txt
```

### Environment file
Create a `.env` file in the project root (never commit this to Git):
```
GOOGLE_PLACES_API_KEY=your_key_here
```
Not needed if you run `simulate_stage2_gm.py` instead of the real Stage 2b.

---

## 3. Project Structure

```
pilot_BE/
│
├── README.md
├── requirements.txt
├── .env                              ← API keys (you create this, not committed)
├── .gitignore
│
├── data/
│   ├── raw/
│   │   ├── sellfi_full/
│   │   │   ├── <your-upload-file>   ← drop your SellFi export here (.xlsx, .csv, or .zip)
│   │   │   └── sellfi_export.csv    ← written by prepare_sellfi.py (do not edit)
│   │   ├── prospect_full/
│   │   │   └── Prospection Leads Hitlist (4).xlsx
│   │   ├── kbo_full/                ← extracted KboOpenData full ZIP
│   │   │   ├── enterprise.csv
│   │   │   ├── establishment.csv
│   │   │   ├── address.csv
│   │   │   ├── activity.csv
│   │   │   ├── denomination.csv
│   │   │   └── ...
│   │   └── kbo_belgium.csv          ← written by prepare_kbo.py
│   │
│   └── processed/
│       ├── stage0_special_cases.csv
│       ├── stage1_kbo_matched.csv
│       ├── stage1_kbo_prospects.csv
│       ├── gm_places_cache.json     ← Places API cache (shared by 2a and 2b)
│       ├── gm_places_raw_matched.csv
│       ├── gm_places_raw_prospects.csv
│       ├── stage2c_gm_matched.csv
│       └── stage2c_gm_prospects.csv
│
├── output/
│   ├── 1_archive_queue.csv
│   ├── 2_sellfi_import_batch.csv
│   ├── 3_rep_review_list.csv
│   └── pipeline_summary.txt
│
└── scripts/
    ├── prepare_sellfi.py            ← run once per new SellFi export
    ├── prepare_kbo.py               ← run once per new KBO extract
    ├── special_case_handling.py     ← Stage 0
    ├── stage1_kbo_match.py          ← Stage 1
    ├── stage2a_prepare_gm.py        ← Stage 2a (enrich from existing gm_status column)
    ├── stage2b_gm_fetch.py          ← Stage 2b (Places API fetch for both datasets)
    ├── stage2c_gm_match.py          ← Stage 2c (address-match Places results)
    ├── stage3_output.py             ← Stage 3 (route to output lists)
    ├── simulate_stage2_gm.py        ← simulate Stages 2b+2c without API key
    └── utils/
        ├── normalise.py             ← address/name normalisation functions
        ├── fuzzy_match.py           ← KBO matching logic
        └── osm_query.py             ← OSM postcode enrichment (used by data prep)
```

---

## 4. Data Inputs You Need to Prepare

### 4.1 SellFi Export — `data/raw/sellfi_full/<any-filename>`

Drop your SellFi export into `data/raw/sellfi_full/`. The filename does not matter.
`prepare_sellfi.py` scans the folder and picks up whatever single `.xlsx`, `.csv`, or `.zip` file is present (excluding `sellfi_export.csv`, which is the pipeline's own output). For `.zip` files the archive must contain exactly one `.xlsx` or `.csv` inside.

> **Rule:** only one upload file should be in `sellfi_full/` at a time. If two qualifying files are found the script errors and lists the candidates.

**Confirmed column names (current export):**

| Column | Type | Notes |
|--------|------|-------|
| `SAP ID` | string | Unique venue ID — pipeline key across all stages |
| `Account Name` | string | Venue trading name |
| `Country` | string | "BELGIUM" or "NETHERLANDS" |
| `ZIP/Postal Code` | string | 4-digit Belgian postcode |
| `Street Name` | string | Already split — no parsing needed |
| `House Number` | string | Already split — may include bus/box suffix |
| `Cluster` | string | e.g. "G4", "P2", "R1" |
| `Account Type` | string | "Customers", "Prospect", "Prospects" |
| `Status` | string | "Open", "Temporarily closed", "Stop activity", "In creation" |
| `Contract Type` | string | Blank or "Competitor Owned" / Immo variant |
| `Google Map Operational Status` | string | Blank in current export. Aliased → `GoogleMap Status` |
| `Geolocation (Latitude)` | float | ~50% populated |
| `Geolocation (Longitude)` | float | ~50% populated |
| `Mobile Phone` | string | ~31.5% populated |

> **Column aliases:** `prepare_sellfi.py` normalises known header variants before processing.
> `Google Map Operational Status` and `Google Maps Status` are both mapped to `GoogleMap Status`.
> Add new variants to `COLUMN_ALIASES` in `prepare_sellfi.py` when future exports change headers.

### 4.2 SellFi Preparation — `scripts/prepare_sellfi.py`

Loads the SellFi upload file, applies three deduplication passes, joins the Prospection Leads Hitlist, and writes `sellfi_export.csv` ready for Stage 0.

#### Deduplication — three passes applied to the SellFi upload only

**Pass 1 — Exact-row clones:** `drop_duplicates()` removes rows where every column is identical.

**Pass 2 — Null / empty SAP ID quarantine:**
Rows with no SAP ID are written to `data/processed/null_id_quarantine.csv` and removed from the main flow.

**Pass 3 — Duplicate SAP IDs (same venue, conflicting status):**
Keeps the single most-active row per ID using this priority order:

| Priority | Status value |
|----------|-------------|
| 0 (keep) | Open |
| 1 | In creation |
| 2 | Temporarily closed / Temp Closed |
| 3 | Stop activity / Stop Activity |
| 4 (drop) | Closed |

#### Hitlist join — two operations

**Operation A — Enrich matched rows:**
For every hitlist row whose `POC Number` matches a SellFi `SAP ID`:
- If `Prospection Lead Type = "Competitor Owned"` → set `Contract Type = "Competitor Owned"`
- `Account Type` is overridden to `"Prospects"` on all matched rows

**Operation B — Append hitlist-only rows:**
Hitlist rows whose `POC Number` does not appear in the SellFi upload are appended as new rows.

| Hitlist column | Output column |
|---|---|
| `POC Number` | `SAP ID` |
| `POC Name` | `Account Name` |
| `Zip Code` | `ZIP/Postal Code` |
| `City` | `City (Hitlist)` |
| `POC Address` | `Street Name` + `House Number` (split by trailing-digit regex) |
| `POC Status (SellFi)` | `Status` |
| `Prospection Lead Type` | `Contract Type` (`"Competitor Owned"` only; all others → blank) |

`Account Type` is hardcoded to `"Prospects"` for all appended rows.

---

### 4.3 KBO Extract — `data/raw/kbo_belgium.csv`

**Source: KBO Open Data full export (local file)**
Download from the KBO Open Data portal as `KboOpenData_*_Full.zip`, extract to `data/raw/kbo_full/`, and run `scripts/prepare_kbo.py`. No API calls needed.

#### What `prepare_kbo.py` does

Joins four KBO source files at the **establishment (BAET) level** — physical venue locations:

- `address.csv` (BAET addresses) → physical location + `DateStrikingOff`
- `activity.csv` → NACE codes (all codes, best sub-code per establishment)
- `establishment.csv` → links establishment to enterprise
- `enterprise.csv` → status (Active/Stopped) + start date
- `denomination.csv` → commercial venue names (NL preferred, FR fallback)

**Deduplication:** normalised address only — one row per physical location. When multiple establishments share an address, the one with the highest NACE tier (Tier 1 > Tier 2) is kept. `co_located_count` records how many were collapsed.

**NACE universe used for matching:**

| Tier | NACE codes |
|------|-----------|
| Tier 1 — Core On-Trade | 5630, 5610, 5611, 5612, 5629, 5621, 5622 |
| Tier 2 — Situational | 5510, 9311, 9312, 9319, 9329, 9200 |
| Tier 3 — German community (47xx postcodes only) | 9499, 9001, 9003, 8559 |

> **Note:** `prepare_kbo.py` loads the full KBO universe (all NACE). Only Tier 1-2 records are used as the matching target in Stage 1. Records at a different NACE that share an address with a SellFi venue are classified `KBO_ACTIVE_WRONGNACE` during the sub-check.

**Key columns in `kbo_belgium.csv`:**

| Column | Notes |
|--------|-------|
| `establishment_number` | KBO establishment number (physical venue) |
| `enterprise_number` | Parent enterprise number |
| `status` | "Active" or "Stopped" |
| `address_struck_off_date` | Non-empty = address deregistered. Used as closure signal alongside `status`. |
| `venue_name` | Commercial name (NL preferred) |
| `street_name` | NL preferred, FR fallback |
| `house_number` | Including bus/box suffix |
| `postcode` | 4-digit, zero-padded |
| `city` | NL preferred, FR fallback |
| `nace_code` | Most specific sub-code (e.g. "5611") |
| `nace_tier` | 1, 2, 3, or 99 (other) |
| `address_normalised` | Normalised matching key |
| `street_name_nl_norm` | Normalised NL street name (component matching) |
| `street_name_fr_norm` | Normalised FR street name (component matching) |
| `house_number_base` | Numeric portion only (e.g. "12A" → 12) |

> **Dataset limitation:** The KBO Open Data export contains **only active enterprises** — stopped/cancelled entities are not included. A non-empty `address_struck_off_date` is used as the closure signal for addresses that have been deregistered within an otherwise active enterprise.

---

## 5. Pipeline Stages — Exact Logic

### Preparation Scripts (run once per new data)

| Script | Input | Output |
|--------|-------|--------|
| `prepare_sellfi.py` | SellFi upload file in `data/raw/sellfi_full/` | `sellfi_export.csv` |
| `prepare_kbo.py` | KBO source CSVs in `data/raw/kbo_full/` | `kbo_belgium.csv` |

---

### Stage 0 — Load, Normalise + Special Cases
**File:** `scripts/special_case_handling.py`
**Input:** `data/raw/sellfi_full/sellfi_export.csv`
**Output:** `data/processed/stage0_special_cases.csv`
**Cost:** Free

**What it does:**
1. Load the SellFi CSV (already deduplicated by `prepare_sellfi.py`)
2. Rename columns to snake_case standard schema
3. Consolidate phone columns (`Mobile Phone`, `Mobile Phone (Account Info)`, `Mobile Phone (Contact Info)`) → `phone`
4. Add computed columns: `market` (BE/NL/OTHER), `pipeline_tag` (empty), `review_flag` (False), `confidence_score` (None)
5. Normalise `sellfi_status`:
   ```
   "Open"               → ACTIVE
   "In creation"        → ACTIVE
   "Closed"             → INACTIVE
   "Temp Closed"        → TEMP_CLOSED
   "Temporarily closed" → TEMP_CLOSED
   "Stop Activity"      → INACTIVE
   "Stop activity"      → INACTIVE
   ```
   Unmapped → `UNKNOWN`
6. Filter to Belgian market only (`market == "BE"`)
7. Apply address normalisation to create `address_normalised`, `street_normalised`, and `house_number_base` columns
8. Apply special-case tagging (first-tag-wins, applied in order):

   **Extraterritorial:**
   | Condition | Tag |
   |-----------|-----|
   | `poc_id` in hardcoded whitelist | `EXTRATERRITORIAL_ACTIVE` |

   These are venues on NATO/EU sovereign land (NATO HQ Brussels postcode 1110, SHAPE Mons 7010, EU institutions 1044–1048). They will never appear in KBO. Maintained in `EXTRATERRITORIAL_POC_IDS` in the script.

   **Contract type screen** (applied only to untagged records):
   | Condition | Tag |
   |-----------|-----|
   | `contract_type` starts with "immo" OR equals "Competitor Owned" | `CONTRACT_CONSTRAIN` |
   | `contract_type` is blank / NaN / empty | `UNKNOWN` — `review_flag = True` |
   | Any other non-blank value | `OTHERS` |

9. Flag address + name duplicates: `possible_duplicate = True` on all records sharing the same `address_normalised + venue_name`. Not auto-removed — routed to rep review.

---

### Stage 1 — KBO Address Matching
**File:** `scripts/stage1_kbo_match.py`
**Input:**
- `data/processed/stage0_special_cases.csv`
- `data/raw/kbo_belgium.csv`
**Output:**
- `data/processed/stage1_kbo_matched.csv` — all SellFi records with KBO columns added
- `data/processed/stage1_kbo_prospects.csv` — KBO Tier 1-2 active establishments NOT matched to any SellFi record
**Cost:** Free

**What it does:**
Match SellFi records against KBO using postcode-blocked component matching.
Skips records already tagged `IMMO_EXCLUDE` or `EXTRATERRITORIAL_ACTIVE`.

**Matching algorithm (component method):**
1. Build a postcode index over both the Tier 1-2 KBO subset (matching target) and the full KBO universe (sub-check)
2. For each SellFi record, find all KBO records with the **same postcode**
3. Run `rapidfuzz.fuzz.token_sort_ratio` between the SellFi `street_normalised` and each KBO `street_name_nl_norm` / `street_name_fr_norm` (whichever scores higher)
4. Auto-match requires: street score ≥ 85 **AND** house number exact match
5. No review queue — anything below auto-match threshold is immediately `KBO_NOT_FOUND`

**Tag assignment:**
| Condition | Tag |
|-----------|-----|
| Street ≥ 85 + exact house number + KBO status Active + on-trade NACE | `KBO_ACTIVE` |
| Street ≥ 85 + exact house number + KBO status Stopped or address struck off | `KBO_INACTIVE` |
| Street ≥ 85 + exact house number + wrong NACE | `KBO_ACTIVE_WRONGNACE` |
| Below threshold | `KBO_NOT_FOUND` → run sub-check |

**Sub-check for `KBO_NOT_FOUND`:**
Search the full KBO universe (all NACE) in the same postcode using full address fuzzy match (≥ 85):
- Found stopped/struck-off record → `KBO_INACTIVE`
- Found active record with non-target NACE → `KBO_ACTIVE_WRONGNACE`
- Found nothing → `KBO_NOTFOUND` (stays as is)

**Combined SellFi + KBO tag:**
After matching, a `sellfi_kbo_combined_tag` column is computed:
```
SELLFI_<sellfi_status>_<kbo_pipeline_tag>
e.g. SELLFI_ACTIVE_KBO_ACTIVE, SELLFI_INACTIVE_KBO_NOTFOUND
```

**File 2 — KBO prospects (`stage1_kbo_prospects.csv`):**
All Tier 1-2 active KBO establishments (active enterprise status AND no struck-off address) that were **not** matched to any SellFi record. Tagged `SELLFI_NOTFOUND_KBO_ACTIVE`. These are net-new venue candidates.

---

### Stage 2a — Prepare GM Status
**File:** `scripts/stage2a_prepare_gm.py`
**Input:** `data/processed/stage1_kbo_matched.csv`
**Output:** `data/processed/stage2a_gm_prepared.csv`
**Cache:** `data/processed/gm_places_cache.json`
**Cost:** Free for records with existing `gm_status`; ~$0.017 per API call for blank records

**What it does:**
For matched SellFi records, enrich `sellfi_kbo_combined_tag` with a Google Maps status suffix:
- Records with an existing value in `gm_status` (from the SellFi export) → map directly, no API call
- Records with blank `gm_status` → call Google Places Text Search API (two-query waterfall)

**GM suffix appended to combined tag:**
| GM result | Suffix |
|-----------|--------|
| `OPERATIONAL` | `_GM_ACTIVE` |
| `CLOSED_PERMANENTLY` | `_GM_INACTIVE` |
| `CLOSED_TEMPORARILY` | `_GM_TEMPCLOSED` |
| Not found / unknown | `_GM_NOTFOUND` |

API results are cached in `gm_places_cache.json` by `poc_id`. Re-running is safe — cached records cost nothing.

`EXTRATERRITORIAL_ACTIVE` records are skipped and passed through unchanged.

---

### Stage 2b — Google Places Fetch
**File:** `scripts/stage2b_gm_fetch.py`
**Inputs:**
- `data/processed/stage1_kbo_matched.csv`
- `data/processed/stage1_kbo_prospects.csv`
**Outputs:**
- `data/processed/gm_places_raw_matched.csv`
- `data/processed/gm_places_raw_prospects.csv`
**Cache:** `data/processed/gm_places_cache.json` (shared with Stage 2a)
**Cost:** ~$0.017 per uncached call. Matched records already cached by Stage 2a cost nothing extra.

**What it does:**
Fetches raw Google Places results for both input datasets and saves all raw fields (place_id, business_status, display_name, formatted_address, lat, lng, postcode). If Stage 2a ran first, matched records are already in the cache — only the KBO prospects dataset triggers new API calls.

**Two-query waterfall per record:**
1. Precise: `{venue_name} {street} {house_number}, {postcode} {city} Belgium`
2. Fallback (if query 1 returns nothing): `{venue_name} {postcode} Belgium`

Results are saved flat (one row per source record) regardless of whether a Places result was found.

> **Simulate without API key:** Run `scripts/simulate_stage2_gm.py` instead of Stages 2b and 2c.
> It generates synthetic Places results from the source records' own address data and writes
> to the same output paths, so Stage 3 is unaffected. Business statuses are assigned using
> tag-informed probabilities (e.g. KBO_ACTIVE → 78% OPERATIONAL). Use this for testing
> the pipeline end-to-end before spending API credits.

---

### Stage 2c — Google Places Match
**File:** `scripts/stage2c_gm_match.py`
**Inputs:**
- `data/processed/stage1_kbo_matched.csv`
- `data/processed/stage1_kbo_prospects.csv`
- `data/processed/gm_places_raw_matched.csv`
- `data/processed/gm_places_raw_prospects.csv`
**Outputs:**
- `data/processed/stage2c_gm_matched.csv`
- `data/processed/stage2c_gm_prospects.csv`
**Cost:** Free

**What it does:**
Matches source records against their Google Places raw results using the same two-method waterfall as Stage 1, then appends a GM suffix to the combined tag.

**Method 1 (primary) — Component: street fuzzy ≥ 85 + exact house number**
Mirrors `best_component_match()` in `fuzzy_match.py`. Compares normalised street from the source record against the street extracted from `gm_formatted_address`.

**Method 2 (fallback) — Full address token_sort_ratio ≥ 85**
Compares source `address_normalised` against a `normalise_address()` built from the Places result.

**Output columns added:**
`gm_place_id`, `gm_business_status`, `gm_result_tag`, `gm_match_method`, `gm_match_score`, `gm_display_name`, `gm_formatted_address`, `sellfi_kbo_gm_combined_tag`

The old `sellfi_kbo_combined_tag` column is replaced by `sellfi_kbo_gm_combined_tag`, which is the full three-part tag:
```
SELLFI_<sellfi_status>_<kbo_tag>_<gm_suffix>
e.g. SELLFI_ACTIVE_KBO_ACTIVE_GM_ACTIVE
     SELLFI_NOTFOUND_KBO_ACTIVE_GM_NOTFOUND
```

---

### Stage 3 — Output Routing
**File:** `scripts/stage3_output.py`
**Input:** `data/processed/stage2c_gm_matched.csv`
**Output:** Three CSV files in `output/` + `pipeline_summary.txt`
**Cost:** Free

Routes every record to one of three output lists based on `sellfi_kbo_gm_combined_tag`. See [Section 8](#8-output-specifications) for details.

---

## 6. Matching Technique — How It Works

### Address Normalisation Rules (`scripts/utils/normalise.py`)

Applied to addresses from ALL sources before any comparison.

```
1. Lowercase everything
2. Remove accents: unidecode() converts é→e, ü→u, etc.
3. Expand abbreviations:
   str/str. → straat
   av/av./ave → avenue
   bd/bd. → boulevard
   pl/pl. → plein
   sq/sq. → square
   r/r. → rue
4. Standardise apartment notation: box/bte/apt/appartement → bus
5. Remove punctuation (dots, commas, hyphens, parentheses)
6. Collapse multiple spaces to single space
7. Strip leading/trailing whitespace
8. Postcode: 4-digit string, zero-padded
9. House number: extract numeric base (e.g. "12A" → 12 for comparison; "12/3" → "12 bus 3")
```

The normalised matching key: `"{street_normalised} {house_number_normalised} {postcode}"`

`normalise_street()` applies the above rules to the street name only (no house number, no postcode). Used in component matching.

`house_number_base()` extracts only the integer portion (`"12A"` → `12`, `"12 bus 3"` → `12`). Used for exact numeric comparison in component matching.

### KBO Matching — Component Method

**Why component instead of full-address fuzzy?**
KBO and SellFi often write the same street name differently (`"Str. De Mol 5"` vs `"De Molstraat 5"`), but the street part and house number are independently matchable. Component matching eliminates false positives from streets with similar names at different numbers.

**Algorithm:**
1. Postcode-blocking: only compare within the same 4-digit postcode
2. For each KBO record in the block, compute street fuzzy score (max of NL and FR variants)
3. If street score ≥ 85: check house number base. If both sides have a numeric base, they must match exactly (difference = 0)
4. If street ≥ 85 + house number match (or one side is missing): auto-match with synthetic score 95

**No review queue:** anything that fails the component threshold goes directly to `KBO_NOT_FOUND` and then the sub-check.

### GM Matching — Same Architecture

Stage 2c mirrors Stage 1 exactly:
- Method 1: component (street ≥ 85 + exact house number) against the street extracted from `gm_formatted_address`
- Method 2 (fallback): full `address_normalised` token_sort_ratio ≥ 85

A Place result that fails both methods is tagged `GM_NOTFOUND` even if a Places result was returned — the record was found but at a different address.

---

## 7. Combined Tag System

Every record gets a three-part combined tag in `sellfi_kbo_gm_combined_tag`:

```
SELLFI_<sellfi_status>_<kbo_tag>_<gm_suffix>
```

**Part 1 — SellFi status (from Stage 0):**

| Value | Meaning |
|-------|---------|
| `ACTIVE` | Open / In creation |
| `INACTIVE` | Closed / Stop activity |
| `TEMP_CLOSED` | Temporarily closed |
| `UNKNOWN` | Blank or unmapped status |
| `NOTFOUND` | KBO prospect — no SellFi record |

**Part 2 — KBO tag (from Stage 1):**

| Value | Meaning |
|-------|---------|
| `KBO_ACTIVE` | Matched to active KBO record, on-trade NACE |
| `KBO_INACTIVE` | Matched to stopped/struck-off KBO record |
| `KBO_ACTIVE_WRONGNACE` | Matched to active KBO record, non-target NACE |
| `KBO_NOTFOUND` | No KBO record found at this address |

**Part 3 — GM suffix (from Stage 2c):**

| Value | Meaning |
|-------|---------|
| `GM_ACTIVE` | Google Maps: OPERATIONAL |
| `GM_INACTIVE` | Google Maps: CLOSED_PERMANENTLY |
| `GM_TEMPCLOSED` | Google Maps: CLOSED_TEMPORARILY |
| `GM_NOTFOUND` | Not found in Google Maps (or address mismatch) |

**Key tag combinations and their meaning:**

| Combined tag | Interpretation | Output list |
|---|---|---|
| `SELLFI_ACTIVE_KBO_ACTIVE_GM_ACTIVE` | Confirmed active — in SellFi, in KBO, open on GM | No action needed |
| `SELLFI_ACTIVE_KBO_INACTIVE_GM_INACTIVE` | Stale closed record | **Archive Queue** |
| `SELLFI_NOTFOUND_KBO_ACTIVE_GM_ACTIVE` | Net-new confirmed prospect | **Import Batch** |
| `SELLFI_NOTFOUND_KBO_ACTIVE_GM_INACTIVE` | KBO active but GM shows closed | **Review List** |
| `SELLFI_NOTFOUND_KBO_ACTIVE_GM_NOTFOUND` | KBO active, not found on GM | **Review List** |

---

## 8. Output Specifications

**Output List 1 — Archive Queue** (`output/1_archive_queue.csv`):
Records matching tag `SELLFI_ACTIVE_KBO_INACTIVE_GM_INACTIVE`.
These are SellFi venues that both KBO and GM confirm are closed. Safe to archive.

**Output List 2 — SellFi Import Batch** (`output/2_sellfi_import_batch.csv`):
Records matching tag `SELLFI_NOTFOUND_KBO_ACTIVE_GM_ACTIVE`.
Net-new venues confirmed active by KBO and Google Maps. Added columns:
- `confidence_level`: "High"
- `suggested_cluster`: "P1"
- `spot_check_needed`: False

**Output List 3 — Rep Review List** (`output/3_rep_review_list.csv`):
Records matching tags `SELLFI_NOTFOUND_KBO_ACTIVE_GM_INACTIVE` or `SELLFI_NOTFOUND_KBO_ACTIVE_GM_NOTFOUND`.
KBO shows these as active prospects, but GM is either closed or can't find them. Added column:
- `spot_check_result`: blank — rep fills this in

**Pipeline Summary** (`output/pipeline_summary.txt`):
Counts + coverage metrics + stakeholder narrative. Includes:
- METRIC-01: Stale Closed Rate (target ≤ 5%)
- METRIC-02: Prospect Data Completion Rate (target ≥ 80%)
- METRIC-03: Pipeline Automation Rate (target ≥ 85%)

All output CSVs contain the full set of pipeline columns for traceability.

---

## 9. How to Run

### Step 0 — Prepare data (run once per new export)
```bash
python scripts/prepare_sellfi.py
python scripts/prepare_kbo.py
```

### Option A — Full pipeline with live Google Maps API
```bash
python scripts/special_case_handling.py
python scripts/stage1_kbo_match.py
python scripts/stage2a_prepare_gm.py   # enriches from existing gm_status column
python scripts/stage2b_gm_fetch.py     # calls Places API (costs money)
python scripts/stage2c_gm_match.py     # address-match the raw results
python scripts/stage3_output.py
```

### Option B — Simulate without API key (recommended for first run / testing)
```bash
python scripts/special_case_handling.py
python scripts/stage1_kbo_match.py
python scripts/simulate_stage2_gm.py   # replaces stages 2b + 2c, free
python scripts/stage3_output.py
```

Each script reads from the previous stage's output in `data/processed/` and writes its own output there. If a stage fails, you can re-run it without rerunning earlier stages.

---

## 10. API Keys and Credentials

### Google Places API

Needed for Stage 2b (`stage2b_gm_fetch.py`). Not needed for the simulation path.

1. Go to https://console.cloud.google.com
2. Create a project, enable "Places API (New)", create a restricted API key
3. Add to `.env`: `GOOGLE_PLACES_API_KEY=AIza...`
4. Estimated cost: ~$0.017 per uncached text search call

> **Cost estimate:** Matched SellFi records where `gm_status` is already populated cost nothing. For the KBO prospects dataset (venues not in SellFi), every record is a new API call. With ~145,000 KBO prospects, full enrichment would cost ~$2,500. Run Stage 2a first — it processes SellFi records from the export's existing data at zero cost. Budget Stage 2b separately.

### KBO / KBO Open Data
No API key. Download manually from the KBO Open Data portal.
Extract the ZIP to `data/raw/kbo_full/` before running `prepare_kbo.py`.

---

## 11. Known Limitations

1. **KBO export contains active enterprises only.** Stopped/cancelled enterprises are absent. Closure is detected via `address_struck_off_date` (struck-off address within an otherwise active enterprise) or via the GM status. The `KBO_INACTIVE` tag catches these struck-off addresses.

2. **House number exact match only.** The component method requires exact house number equality. Venues where SellFi and KBO disagree on the house number (e.g. "12" vs "12A") will fall through to `KBO_NOTFOUND` and sub-check. The sub-check uses full address fuzzy match and may recover them.

3. **GM match depends on Places returning a Belgian address.** If the Places API returns a result from outside Belgium or with a missing postcode, `stage2c_gm_match.py` will tag it `GM_NOTFOUND` (address mismatch). The record goes to the review list.

4. **NL / KVK matching** — pipeline is BE only. KVK API integration is Phase 2.

5. **Competitor detection** — `current_brewer` field analysis is not in this pipeline.

6. **Volume model scoring** — new KBO prospects cannot be scored by the volume model (it requires a SellFi record). New venues are left without a volume estimate.

7. **`CONTRACT_CONSTRAIN` covers both Immo and Competitor Owned.** These records are excluded from the KBO matching and appear in neither output list. Confirm contract type with the rep on first visit before importing.

---

*README version: June 2026 | Belgium full-market pipeline, Stages 0–1–2a–2b–2c–3, Google Maps enrichment included.*
