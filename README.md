# Belgium Pilot — Prospect Validation Pipeline
### README 

> **What this is:** A local Python pipeline that validates the prospect data quality for the Belgium market. It cross-matches SellFi records against KBO (Belgian business registry) and OSM (OpenStreetMap), tags every record with a status, and produces four output lists. 
>
> **Who runs this:** You, locally.
> **Language:** Python 3.10+
> **Cost to run pilot:** ~€0–20 (Google Maps API only fires on unresolved records)

---

## Table of Contents

1. [Project Goal](#1-project-goal)
2. [Prerequisites](#2-prerequisites)
3. [Project Structure](#3-project-structure)
4. [Data Inputs You Need to Prepare](#4-data-inputs-you-need-to-prepare)
5. [Pipeline Stages — Exact Logic](#5-pipeline-stages--exact-logic)
6. [Matching Technique — How It Works](#6-matching-technique--how-it-works)
7. [Decision Tree — All Scenarios](#7-decision-tree--all-scenarios)
8. [Output Specifications](#8-output-specifications)
9. [How to Run](#9-how-to-run)
10. [What to Ask Claude Code to Build](#10-what-to-ask-claude-code-to-build)
11. [API Keys and Credentials](#11-api-keys-and-credentials)
12. [Known Limitations for the Pilot](#12-known-limitations-for-the-pilot)

---

## 1. Project Goal

The Belgium pilot is a **zero-budget proof of concept running Stages 0–4 only** — entirely free sources. Stage 5 (Google Maps new API calls) is deliberately excluded until budget is approved. The pilot uses `gm_business_status` already in SellFi for closure checks — no new GM calls needed.

The pilot answers four questions without spending anything:

1. **Whitespace count** — How many venues exist in KBO that are not in SellFi at all? (Layer 2 — `KBO_MISSING` tag count)
2. **Stale record count** — How many SellFi records are stale closed venues inflating our metrics? (B-scenario count)
3. **Corrected Visibility %** — A credible coverage % for Belgium once stale records are removed. (Layer 1 metric)
4. **Budget justification** — Once whitespace is proven with real numbers, the cost of Stage 5 GM enrichment becomes a justified investment rather than a speculative request.


**The stakeholder narrative the pilot should produce:**
> *"In Belgium, KBO shows **[KBO total]** active on-trade venues. Our system currently knows
> **[SellFi minus B-scenarios]** of them — **[Visibility %]** coverage. That means
> **[KBO_MISSING count]** venues have never been in our system. We identified
> **[KBO_MISSING_OSM_FOUND count]** of them with high confidence, spot-checked **[N]**
> manually — **[M]** were real, open, beer-relevant. Additionally, we found
> **[GM_CLOSED + KBO_INACTIVE count]** stale records showing closed venues as active —
> inflating our coverage numbers by **[%]**. All of this was found in [X] days at zero cost.
> To enrich these new prospects with phone numbers and confirm the remaining uncertain venues,
> we need [Stage 5 budget]."*

---

## 2. Prerequisites

### Python version
Python 3.10 or higher.

### Install dependencies
`requirements.txt` with these packages:

```
pandas>=2.0.0
rapidfuzz>=3.0.0
requests>=2.31.0
openpyxl>=3.1.0
python-dotenv>=1.0.0
tqdm>=4.65.0
unidecode>=1.3.6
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

---

## 3. Project Structure

Folder structure:

```
antwerp_pilot/
│
├── README.md                    ← this file
├── requirements.txt
├── .env                         ← API keys (you create this, not committed)
├── .gitignore                   ← ignore .env and data/raw/
│
├── data/
│   ├── raw/                     ← input files (you place these here manually)
│   │   ├── sellfi_full/         ← drop your SellFi export here (.xlsx or .csv, any filename)
│   │   │   └── sellfi_export.csv    ← pipeline output written by prepare_sellfi.py (do not edit)
│   │   └── constrain_blacklist.csv   ← Immo/competitor-tied contract constrain address blacklist (optional)
│   │
│   └── processed/               ← intermediate files written by pipeline
│       ├── stage0_special_cases.csv
│       ├── stage2_kbo_matched.csv
│       ├── stage4_osm_checked.csv
│       └── stage5_gm_validated.csv
│
├── output/                      ← final four output lists
│   ├── 1_archive_queue.csv
│   ├── 2_sellfi_import_batch.csv
│   ├── 3_rep_review_list.csv
│   ├── 4_manual_check_queue.csv
│   └── pipeline_summary.txt     ← counts + coverage metrics
│
├── scripts/
│   ├── stage0_special_cases_handling.py
│   ├── stage2_kbo_match.py
│   ├── stage4_osm_check.py
│   ├── stage5a_gm_validate.py
│   ├── stage5b_phone_enrichment.py  ← optional for pilot
│   ├── stage6_output.py
│   ├── utils/
│   │   ├── normalise.py         ← address normalisation functions
│   │   ├── fuzzy_match.py       ← matching logic
│   │   └── osm_query.py         ← Overpass API calls
│   └── run_pipeline.py          ← master script that runs all stages in order
│
└── notebooks/
    └── pilot_analysis.ipynb     ← optional: exploratory analysis + charts
```

---

## 4. Data Inputs You Need to Prepare

### 4.1 SellFi Export — `data/raw/sellfi_full/<any-filename>`

Request this from the technical team and drop the file into `data/raw/sellfi_full/`.
**The filename does not matter.** `prepare_sellfi.py` scans the folder and picks up
whatever single `.xlsx`, `.csv`, or `.zip` file is present (excluding `sellfi_export.csv`,
which is the pipeline's own output). For `.zip` files the archive must contain exactly
one `.xlsx` or `.csv` inside. If you receive a new export, replace the old file and
re-run `prepare_sellfi.py` — no path changes needed anywhere.

> **Rule:** only one upload file should be in `sellfi_full/` at a time.
> If two qualifying files are found the script errors and lists the candidates.

**Confirmed column names (current export `POC_BE_SellFI.csv`):**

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
| `Vol_Last_6M` | string | Blank in current export — populated later
| `Status` | string | "Open", "Temporarily closed", "Stop activity", "In creation" |
| `Contract Type` | string | Blank in current export — populated from hitlist for Competitor Owned |
| `Google Map Operational Status` | string | Blank in current export. Aliased → `GoogleMap Status` by `prepare_sellfi.py` |
| `Geolocation (Latitude)` | float | ~50% populated in current export |
| `Geolocation (Longitude)` | float | ~50% populated in current export |
| `Mobile Phone` | string | ~31.5% populated in current export |

> **Column aliases:** `prepare_sellfi.py` normalises known header variants before processing.
> `Google Map Operational Status` and `Google Maps Status` are both mapped to `GoogleMap Status`.
> Add new variants to `COLUMN_ALIASES` in `prepare_sellfi.py` when future exports change headers.

### 4.2 SellFi Preparation & Hitlist Join — `scripts/prepare_sellfi.py`

`prepare_sellfi.py` loads the SellFi upload file, applies three deduplication passes,
joins the Prospection Leads Hitlist, and writes `sellfi_export.csv` ready for Stage 0.

#### Deduplication — three passes applied to the SellFi upload only

**Pass 1 — Exact-row clones**
`drop_duplicates()` removes rows where every column is identical.
Catches copy-paste accidents in the source export.

**Pass 2 — Null / empty SAP ID quarantine**
Rows with no SAP ID cannot be matched, tracked, or deduplicated.
They are written to `data/processed/null_id_quarantine.csv` and removed from the main flow.
A warning is logged with the count. Review these rows manually — some are real venues
that were never assigned an ID (common in Prospect rows appended from the hitlist).

**Pass 3 — Duplicate SAP IDs (same venue, conflicting status)**
If the same SAP ID appears more than once, the pipeline keeps the single most-active
row per ID using this priority order:

| Priority | Status value |
|----------|-------------|
| 0 (keep) | Open |
| 1 | In creation |
| 2 | Temporarily closed / Temp Closed |
| 3 | Stop activity / Stop Activity |
| 4 (drop) | Closed |

Ties within the same priority level keep the first occurrence in the file.
Dropped rows are not written anywhere — the count is logged to console.

> **Why not flag them for review instead of dropping?**
> A SAP ID is a unique venue key. Two rows with the same key represent the same physical
> venue at different points in time. Passing both downstream would double-count the venue
> in all metrics. Keeping the most-active status is the correct merge rule.

#### Hitlist join — two operations

**Operation A — Enrich matched rows**
For every hitlist row whose `POC Number` matches a SellFi `SAP ID`:
- If `Prospection Lead Type = "Competitor Owned"` → set `Contract Type = "Competitor Owned"`
- All other Lead Type values (`"With ABI history"`, `"With no ABI history"`) → `Contract Type` left blank
- `Account Type` is overridden to `"Prospects"` on **all** matched rows regardless of Lead Type

**Operation B — Append hitlist-only rows**
Hitlist rows whose `POC Number` does not appear in the SellFi upload are appended as new rows.
Column mapping applied:

| Hitlist column | Output column | Notes |
|---|---|---|
| `POC Number` | `SAP ID` | |
| `POC Name` | `Account Name` | |
| `Zip Code` | `ZIP/Postal Code` | |
| `City` | `City (Hitlist)` | |
| `POC Address` | `Street Name` + `House Number` | split by trailing-digit regex |
| `POC Status (SellFi)` | `Status` | left blank if source is blank — no default applied |
| `Prospection Lead Type` | `Contract Type` | `"Competitor Owned"` only; all others → blank |
| *(all others)* | blank | Lat, Lng, Phone, GoogleMap Status set to empty string |

`Account Type` is hardcoded to `"Prospects"` for all appended rows.

> **Blank Status rule:** if `POC Status (SellFi)` is empty in the hitlist, `Status` is left
> blank in the output. No default value is applied. This preserves the original data
> quality signal rather than masking missing information with a fabricated status.

**After the hitlist join, address + name duplicates are flagged in Stage 0** (not here):
Different SAP IDs can legitimately share a building address. These are flagged
`possible_duplicate = True` rather than dropped, so a rep can verify on first contact.

---

### 4.3 KBO Extract — `data/raw/kbo_full/kbo_belgium.csv`

**Source: KBO Open Data full export (local file)**
Downloaded from KBO Open Data portal as `KboOpenData_*_Full.zip`.
Already extracted to `data/raw/kbo_full/`. No API calls needed — `scripts/prepare_kbo.py` reads directly from the local files.

#### NACE codes included

The pipeline uses the full KBO universe (1,239,194 establishments, all NACE codes). The following codes are relevant for the beer On-Trade channel:

**Tier 1 — Core On-Trade (primary targets):**

| NACE | Description | Belgium count |
|------|-------------|-------------:|
| `5611` | Café-restaurants, tavernen (sub-codes) | 60,982 |
| `5621` | Event / banquet / wedding catering | 27,053 |
| `5630` | Cafés, bars, drinkgelegenheden | 13,121 |
| `5622` | Contract catering (stadiums, offices, airlines) | 1,939 |
| `5612` | Food trucks / mobile food service | 1,024 |
| `5610` | Restaurants, full service | 48 |
| `5629` | Other food service (canteens, student restaurants) | 6 |
| **Tier 1 total** | | **104,173** |

**Tier 2 — Situational beer-serving venues:**

| NACE | Description | Belgium count |
|------|-------------|-------------:|
| `9329` | Recreation: snooker halls, domains, gaming arcades | 28,748 |
| `9319` | Sport clubs: football, tennis, athletics, federations | 18,734 |
| `9311` | Sports facility operators (stadiums, arenas, pools) | 5,395 |
| `9312` | Sport clubs: cycling, water, combat, equestrian | 5,029 |
| `9200` | Gaming halls, casinos, lottery (captive audience) | 3,951 |
| `5510` | Hotels & similar accommodation (hotel bars) | 2,275 |
| **Tier 2 total** | | **64,132** |

**Pipeline universe (Tier 1 + 2): 168,305 establishments** used for matching and baseline metrics.

**Excluded (off-trade or not beer-relevant):**
- `4725` — Retail dranken / slijterijen (off-trade channel)
- `4724` — Bakeries
- `5530/5520/5540/5552/5590` — Camping, B&B, holiday homes (marginal volume, out of pilot scope)
- `9313` — Fitness centres (low beer relevance)
- `9321` — Theme parks (only 40 entities, niche)

**Total records in `kbo_belgium.csv`: 1,239,194** (all NACE — full universe)


#### Important: KBO export contains active enterprises only

> **Dataset limitation discovered during pilot setup:** The KBO Open Data full export
> contains **only active enterprises** — stopped/cancelled entities are not included.
> The original README assumed both Active and Stopped records would be available.
>
> **Impact on Stage 2b (closure sub-check):**
> The `StopDate` / `Stopped` status field is not available in this export.
> Instead, address-level closure is indicated by the `DateStrikingOff` field in
> `address.csv`. The pipeline uses
> `address_struck_off_date` in `kbo_belgium.csv` as the KBO-side closure signal
> for Stage 2b. A non-empty `address_struck_off_date` should be treated as
> equivalent to `KBO_INACTIVE` for routing purposes.

**Columns in `kbo_belgium.csv`:**

| Column | Notes |
|--------|-------|
| `enterprise_number` | KBO enterprise number (e.g. "0123.456.789") |
| `status` | Always "Active" in this export |
| `start_date` | Registration date |
| `address_struck_off_date` | Date address was struck off (blank = address still active). Use as closure signal in Stage 2b. |
| `street_name` | Street name (NL preferred, FR fallback) |
| `house_number` | House number, including bus/box suffix |
| `postcode` | 4-digit postcode |
| `city` | City name (NL preferred, FR fallback) |
| `nace_code` | Primary NACE activity code (most specific sub-code available) |
| `address_normalised` | Normalised matching key for Stage 2 fuzzy matching |

> **Note:** `enterprise.csv`, `address.csv`, and `activity.csv` are joined on
> `EnterpriseNumber` by `scripts/prepare_kbo.py`. Re-run this script if the
> KBO source files are updated.

---

## 5. Pipeline Stages — Exact Logic

### Stage 0 — Load, Normalise + Special Cases
**File:** `scripts/stage0_special_cases_handling.py`
**Input:** `data/raw/sellfi_export.csv` (produced by `prepare_sellfi.py`)
**Output:** `data/processed/stage0_special_cases.csv`
**Cost:** Free

**What it does:**
1. Load the SellFi CSV (already deduplicated by `prepare_sellfi.py` — see Section 4.3)
2. Rename columns to snake_case standard schema:
   - `SAP ID` → `poc_id`
   - `Account Name` → `venue_name`
   - `Country` → `country`
   - `ZIP/Postal Code` → `postcode`
   - `Street Name` → `street_name`
   - `House Number` → `house_number`
   - `City (Hitlist)` → `city`
   - `Cluster` → `cluster`
   - `Account Type` → `account_type`
   - `Status` → `sellfi_status`
   - `Contract Type` → `contract_type`
   - `GoogleMap Status` → `gm_status`
   - `Geolocation (Latitude)` → `lat`
   - `Geolocation (Longitude)` → `lng`
   - `Mobile Phone` / `Mobile Phone (Account Info)` / `Mobile Phone (Contact Info)` → `phone` (consolidated)
3. Add computed columns:
   - `market`: `"BE"` if country == "BELGIUM", `"NL"` if country == "NETHERLANDS", else `"OTHER"`
   - `pipeline_tag`: empty string `""` — filled progressively
   - `review_flag`: `False`
   - `confidence_score`: `None`
4. Normalise `sellfi_status` to pipeline categories:
   ```
   "Open"               → ACTIVE_CUSTOMER
   "In creation"        → ACTIVE_CUSTOMER
   "Closed"             → INACTIVE
   "Temp Closed"        → TEMP_CLOSED
   "Temporarily closed" → TEMP_CLOSED
   "Stop Activity"      → INACTIVE
   "Stop activity"      → INACTIVE
   ```
   Any unmapped status → `UNKNOWN` and log to console
5. Apply address normalisation (see Section 6) to create `address_normalised` column:
   - Combine `street_name` + `house_number` + `postcode` into one normalised string
   - This becomes the matching key for Stage 2
6. Flag address + name duplicates:
   - Compute a key: `address_normalised + "|" + venue_name (lowercased)`
   - If more than one record shares this key, set `possible_duplicate = True` on all of them
   - These are **not auto-removed** — multiple real venues can share a building address
   - Records with `possible_duplicate = True` are routed to the rep review list in Stage 6
   - Log the count of flagged records to console
7. Special-case tagging (first-tag-wins — applied in order):

   **Extraterritorial:**

   | Condition | Tag | Action |
   |-----------|-----|--------|
   | `poc_id` in hardcoded whitelist | `EXTRATERRITORIAL_ACTIVE` | Exempt from KBO check. Never appears in KBO — sovereign land (NATO/EU). Routed to Confirmed Active in Stage 6. |

   Whitelist covers ~25 venues: NATO HQ Brussels (postcode 1110), SHAPE Mons (7010), EU institutions (1044–1048). List is stable; maintain manually in `EXTRATERRITORIAL_POC_IDS` in the script.

   **Contract type (IMMO) screen** — applied only to records not already tagged above:

   | Condition | Tag | Action |
   |-----------|-----|--------|
   | `contract_type` contains `"immo"` (case-insensitive) | `IMMO_EXCLUDE` | Held back from all downstream stages. |
   | `contract_type` is blank / NaN / empty string | `IMMO_UNKNOWN` | `review_flag = True`. Proceeds to Stage 2. |
   | Any other non-blank value | `NOT_IMMO` | Proceeds to Stage 2. |

   > **Note:** For net-new venues found in KBO (not yet in SellFi), `contract_type` will always be blank — `IMMO_UNKNOWN` is correct; the rep confirms on first visit.

8. Log counts: total records, records per market, records per sellfi_status, special-case tag counts, missing coordinates count

---

### Stage 2 — KBO Address Matching
**File:** `scripts/stage2_kbo_match.py`
**Input:**
- `data/processed/stage0_special_cases.csv` (SellFi records to match)
- `data/raw/kbo_antwerp.csv` (KBO reference dataset)
**Output:** `data/processed/stage2_kbo_matched.csv`
**Cost:** Free

**What it does:**
Match SellFi records against KBO using fuzzy address matching.
Only process records that are NOT tagged `IMMO_EXCLUDE` or `EXTRATERRITORIAL_ACTIVE`.

**Matching algorithm** (see Section 6 for full detail):
1. Normalise KBO addresses using same rules as SellFi (see Section 6)
2. For each SellFi record, find all KBO records with the **same postcode**
   (postcode-blocking — only compare within the same postal area)
3. Run `rapidfuzz.fuzz.token_sort_ratio` between the SellFi `address_normalised`
   and each KBO `address_normalised` in the same postcode block
4. Take the highest-scoring KBO match

**Threshold rules:**

| Score | Tag | Action |
|-------|-----|--------|
| ≥ 85% | `KBO_ACTIVE` (if KBO status = Active) | Auto-match. Store `kbo_enterprise_number` and `kbo_nace_code`. Proceed to Stage 4. |
| ≥ 85% | `KBO_INACTIVE` (if KBO status = Stopped) | Tag `KBO_INACTIVE`. Confirmed closed. Stop here. |
| 70–84% | `KBO_REVIEW` | Add to manual review queue. Store best match details and score. |
| < 70% | `KBO_NOT_FOUND` | Run sub-check (Step 3b below) |

**Step 3b — Sub-check for KBO_NOT_FOUND:**
Search KBO for any record at the same address regardless of NACE code or status:
- Found inactive record → tag `KBO_INACTIVE` (venue closed or restructured)
- Found active record with different NACE → tag `KBO_WRONG_NACE` (no longer a bar)
- Found nothing → tag `KBO_MISSING` → proceed to Stage 4

> **Key rule:** `KBO_INACTIVE` records stop here. These are your confirmed-closed venues. Archive without any GM API call.

**Additional columns to add:**
- `kbo_enterprise_number`: matched KBO enterprise number (blank if no match)
- `kbo_nace_code`: NACE code from KBO match
- `kbo_match_score`: fuzzy match score (0–100)
- `kbo_match_status`: "Active" / "Stopped" / "Not found"

Log counts per tag. Log records per postcode. Flag any postcodes with zero KBO records (data gap).

---

### Stage 4 — OSM Cross-Check
**File:** `scripts/stage4_osm_check.py`
**Input:** `data/processed/stage2_kbo_matched.csv`
**Output:** `data/processed/stage4_osm_checked.csv`
**Cost:** Free

**OSM data source:**
`data/processed/osm_belgium_cache.json` — pre-downloaded bulk export of all Belgian
bar, pub, café, restaurant, nightclub and biergarten nodes via `scripts/download_osm_cache.py`.
No API calls at runtime — all lookups are against the local file.

**What it does:**
For each record not already resolved (`IMMO_EXCLUDE`, `GM_CLOSED`, `KBO_INACTIVE`,
`KBO_WRONG_NACE` are skipped), run a three-method waterfall that mirrors the KBO
matching pipeline in Stage 2. A record is `OSM_FOUND` as soon as any method matches.

**Three-method waterfall (KBO-aligned):**

| Method | Technique | Threshold | Needs coords? |
|--------|-----------|-----------|---------------|
| 1 — Address fuzzy | `token_sort_ratio` on `normalise_address()` output, postcode-blocked | ≥ 85 high / 70–84 medium | No |
| 2 — Name fuzzy | `token_sort_ratio` on `normalise_name()` output, postcode-blocked | ≥ 85 | No |
| 3 — Proximity | Haversine ≤ 50m, spatial-grid-blocked | within 50m | Yes |

**Postcode enrichment (`osm_query.derive_postcodes`):**
Only 28.6% of OSM nodes carry an `addr:postcode` tag. At load time, nodes missing
this tag are assigned the postcode of the nearest Belgian centroid using the `pgeocode`
offline dataset (2,781 entries, no internet needed). This lifts postcode index
coverage from 28.6% → 100%, making Methods 1 and 2 available for all nodes on
all SellFi records regardless of whether the SellFi record has coordinates.

**`normalise_name()` (Method 2):**
Both the SellFi venue name and the OSM `name` tag are passed through `normalise_name()`
before comparison: `unidecode` (accents removed) + lowercase + strip non-alphanumeric
+ collapse spaces. This matches the treatment `normalise_address()` gives to Method 1.
Examples: `"L'Amnézia"` → `"l amnezia"`, `"Brasserie & Co."` → `"brasserie co"`.

**Tag assignment:**

| KBO tag | OSM result | Final tag |
|---------|-----------|-----------|
| `KBO_ACTIVE` | `OSM_FOUND` | `CONFIRMED_ACTIVE` |
| `KBO_ACTIVE` | `OSM_MISSING` | `KBO_ONLY` |
| `KBO_MISSING` | `OSM_FOUND` | `KBO_MISSING_OSM_FOUND` — high-confidence new prospect |
| `KBO_MISSING` | `OSM_MISSING` | `KBO_MISSING_OSM_MISSING` — manual spot-check needed |

> **Pilot rule:** `KBO_MISSING_OSM_FOUND` venues go directly into the SellFi import batch.
> `KBO_MISSING_OSM_MISSING` venues go to the manual check queue.
> Target: spot-check the top 20–30 by Google search to confirm open + beer-relevant.

---

### Stage 5 — Google Maps API Calls — ⛔ NOT IN PILOT

**Stages 5a and 5b are explicitly excluded from the Antwerp pilot.**

They are deferred to after budget approval. The pilot results are the justification
for this budget — you cannot spend it before you have the evidence.

| Stage | What it does | Cost | Status |
|-------|-------------|------|--------|
| 5a | GM validation for net-new venues (business_status only) | ~$5–7 per 1,000 calls | **Deferred** |
| 5b | Phone + opening hours enrichment for confirmed active venues | ~$17 per 1,000 calls | **Deferred** |

**Why not in the pilot:**
- Stages 0–4 already prove the whitespace gap using entirely free sources
- `KBO_MISSING_OSM_FOUND` records are sufficient evidence without GM confirmation
- The pilot's job is to produce the number that justifies Stage 5 spend
- Running Stage 5 before budget approval inverts the logic

**When Stage 5 gets built:**
After the pilot is presented to stakeholders and Stage 5 budget is approved,
add `stage5a_gm_validate.py` and `stage5b_phone_enrichment.py` to the project.
The pipeline is designed so these stages slot in cleanly after Stage 4 —
the tag structure is already set up to route the right records to them.

**Estimated pilot API cost: ~€0**



---

### Stage 6 — Whitespace Discovery + Final Output
**File:** `scripts/stage6_output.py`
**Input:** `data/processed/stage5_gm_validated.csv`
**Output:** Four CSV files in `output/` + `pipeline_summary.txt`
**Cost:** Free

**What it does:**
Route every record to one of four output lists based on `pipeline_tag`:

**Output List 1 — Archive Queue** (`output/1_archive_queue.csv`):
Records that should be archived in SellFi (venue closed, no longer active).
Tags included: `GM_CLOSED`, `KBO_INACTIVE`, `CONFIRMED_CLOSED`

**Output List 2 — SellFi Import Batch** (`output/2_sellfi_import_batch.csv`):
Net-new venues to be presented as new prospect candidates.
Tags included:
- `KBO_MISSING_OSM_FOUND` → confidence_level = "Medium-High" (KBO + OSM confirm)
- `KBO_MISSING_OSM_MISSING` → confidence_level = "Low" (KBO only, needs manual spot-check)

Add columns:
- `confidence_level`: "Medium-High" (KBO+OSM) / "Low" (KBO only)
- `immo_flag`: always `"IMMO_UNKNOWN"` for new venues
- `suggested_cluster`: `"P1"` (default P-cluster for new prospects)
- `spot_check_needed`: `True` for KBO_MISSING_OSM_MISSING, `False` for KBO_MISSING_OSM_FOUND

> **Note:** These are candidates for SellFi import, not final imports.
> Stage 5 (Google Maps validation) is needed before actual import — that happens
> after budget approval. The pilot uses this list to demonstrate the opportunity.

**Output List 3 — Rep Review List** (`output/3_rep_review_list.csv`):
Records needing human review before action. Includes:
- `KBO_REVIEW` (70–84% fuzzy match — probable but not certain)
- `KBO_WRONG_NACE` (different business type at address — may be restructure)
- `TEMP_CLOSED_CONFIRMED` (temporarily closed — worth re-checking)
- Any record with `review_flag = True`

**Output List 4 — Manual Check Queue** (`output/4_manual_check_queue.csv`):
Unresolvable records. Includes:
- `UNRESOLVABLE` (GM couldn't find the venue)
- `KBO_MISSING_OSM_MISSING` (not in any external source)
- Any records where the pipeline threw an error or had missing coordinates

**Coverage Metrics + Success Metrics** (`output/pipeline_summary.txt`):
Calculate and print:

```
=== ANTWERP PILOT — PIPELINE SUMMARY ===
Run date: {date}
Postcodes: 2000, 2018, 2020, 2030, 2040, 2050, 2060, 2100, 2140, 2170, 2180, 2600, 2610, 2660
NACE codes: 5630, 5610, 5510, 9311

INPUT
  Total SellFi records (Belgium):          {n}
  KBO records (NACE 5630+5610+5510+9311):  {n}
    of which Active:                       {n}
    of which Stopped:                      {n}

PIPELINE RESULTS
  IMMO_EXCLUDE:                            {n} ({pct}%)
  GM_CLOSED (B-scenarios):                 {n} ({pct}%)
  KBO_INACTIVE (B confirmed):              {n} ({pct}%)
  KBO_WRONG_NACE (D scenarios):            {n} ({pct}%)
  CONFIRMED_ACTIVE:                        {n} ({pct}%)
  KBO_ONLY:                                {n} ({pct}%)
  KBO_MISSING_OSM_FOUND (new, confirmed):  {n} ({pct}%)
  KBO_MISSING_OSM_MISSING (new, check):    {n} ({pct}%)
  Review queue (70-84% match):             {n} ({pct}%)
  Unresolvable:                            {n} ({pct}%)

── BASELINE METRICS (fill in after pilot) ──────────────────

BASELINE-01 · Layer 1 — Market Visibility %
  Formula: (SellFi On Trade − GM_CLOSED − KBO_INACTIVE) ÷ KBO active NACE 56.x × 100
  SellFi corrected count:                  {n}
  KBO active NACE count:                   {n}
  Visibility %:                            {pct}%   [target: ≥ 75%]

BASELINE-02 · Layer 2 — Whitespace Count
  KBO_MISSING count (never in our system): {n}
  (= venues completely invisible to us)

BASELINE-03 · Layer 3 — Prospect Coverage %
  Formula: P-cluster prospects (minus B) ÷ (KBO active − active customers) × 100
  Current P-cluster prospects (Antwerp):   {n}
  Prospect Coverage %:                     {pct}%

── PROJECT SUCCESS METRICS (targets) ───────────────────────

METRIC-01 · Prospect Coverage — target ≥ 75%
  Current: {pct}%  →  Target: ≥ 75%
  (same formula as Baseline-01, tracked monthly after new prospects loaded)

METRIC-02 · Stale Closed POC Rate — target ≤ 5%
  Formula: (GM_CLOSED + KBO_INACTIVE) ÷ Total SellFi On Trade × 100
  Stale records found:                     {n}
  Stale rate:                              {pct}%   [target: ≤ 5%]

METRIC-03 · Prospect Data Completion Rate — target ≥ 80%
  Required fields (8): venue name, street, postcode, city, NACE/venue type,
                        phone, GPS coordinates, gm_business_status
  Average completion across all prospects: {pct}%   [target: ≥ 80%]
  (Stage 2 adds NACE. Stage 4 adds GPS confirmation. Stage 5b adds phone — post-pilot.)

METRIC-04 · Pipeline Automation Rate — target ≥ 85%
  Formula: auto-classified records ÷ total records × 100
  Auto-classified (no manual review needed): {n}
  Tags counted as auto: CONFIRMED_ACTIVE, KBO_ONLY, IMMO_EXCLUDE,
                         GM_CLOSED, KBO_INACTIVE, KBO_MISSING_OSM_FOUND
  Tags counted as manual: KBO_REVIEW (70-84%), UNRESOLVABLE, KBO_WRONG_NACE
  Automation rate:                         {pct}%   [target: ≥ 85%]

METRIC-05 · Cost Per Net New Prospect — target ≤ €0.10
  Total API cost this run:                 €{amount}
  (Pilot: €0 — Stages 0-4 only, no GM calls)
  Net new prospects in discovery list:     {n}
  Cost per new prospect:                   €{amount}   [target: ≤ €0.10]

── SPOT-CHECK INSTRUCTIONS ─────────────────────────────────

KBO_MISSING_OSM_FOUND records (high confidence): {n}
  → These go directly to the discovery list. No spot-check needed for the pilot.

KBO_MISSING_OSM_MISSING records (low confidence): {n}
  → Manually spot-check the top 20-30 by searching Google for each venue name + address.
  → Confirm: is the venue open? Is it beer-relevant (bar, pub, café, restaurant)?
  → Record result in output/3_rep_review_list.csv column "spot_check_result"

── STAKEHOLDER NARRATIVE (fill in numbers) ─────────────────

"In Antwerp, KBO shows [KBO active count] active on-trade venues. Our system currently
knows [SellFi minus B-scenarios] of them — [Visibility %] coverage. That means
[KBO_MISSING count] venues have never been in our system. We identified
[KBO_MISSING_OSM_FOUND count] of them with high confidence. Additionally, we found
[GM_CLOSED + KBO_INACTIVE count] stale records showing closed venues as active —
inflating our coverage numbers by [Stale rate %]. All of this was found in [X] days
at zero cost. To enrich these new prospects with phone numbers and confirm the remaining
[KBO_MISSING_OSM_MISSING count] uncertain venues, we need Stage 5 budget (~$[estimate])."
```

---

## 6. Matching Technique — How It Works

This is the core of the pipeline. The problem: SellFi, KBO, and OSM all describe the
same physical venue using different naming conventions, abbreviations, and formatting.
There is no shared ID across systems. The only reliable anchor is the physical address.

### Address Normalisation Rules

Applied to addresses from ALL sources before any comparison.
Implement in `scripts/utils/normalise.py`.

```python
# Rules to implement (in order):
# 1. Lowercase everything
# 2. Remove accents: unidecode() converts é→e, ü→u, etc.
# 3. Expand abbreviations:
#    str/str. → straat
#    av/av./ave → avenue
#    bd/bd. → boulevard
#    laan → laan (no change)
#    pl/pl. → plein
#    gr/gr. → grote  (e.g. "Gr. Markt" → "grote markt")
#    sq/sq. → square
#    r/r. (as in "r. de") → rue
# 4. Standardise apartment notation → all become "bus":
#    box/bte/apt/apt./appartement → bus
# 5. Remove punctuation: dots, commas, hyphens, parentheses stripped
# 6. Collapse multiple spaces to single space
# 7. Strip leading/trailing whitespace
# 8. Postcode: strip spaces, ensure 4-digit string (zero-pad if needed)
# 9. House number: extract numeric portion only for exact matching
#    "12A" → "12a" (keep letter suffix lowercased)
#    "12 bus 3" → "12 bus 3"
#    "12/3" → "12 bus 3"

# The normalised matching key is constructed as:
# "{street_normalised} {house_number_normalised} {postcode}"
# Example: "hoofdstraat 12a bus 3 2000"
```

### Three Matching Methods (applied in order)

**Method 1 — Fuzzy Address Matching (Primary, handles ~80% of records)**

Library: `rapidfuzz.fuzz.token_sort_ratio`

Why token_sort_ratio: word order doesn't matter. "straat hoofdweg 12" and
"hoofdweg straat 12" score identically. This handles the many cases where KBO
writes `"Straat De Mol 5"` and SellFi writes `"De Molstraat 5"`.

Postcode-blocking: only compare SellFi record against KBO records with the
**same 4-digit postcode**. This reduces comparisons from ~50k to ~50–100 per record.

Thresholds:
- ≥ 85% → auto-match → `KBO_ACTIVE`
- 70–84% → review queue → `KBO_REVIEW`
- < 70% → no match → proceed to Method 2

**Method 2 — Coordinate Proximity (Fallback for unmatched records)**

For records where Method 1 scores < 70% but the record has lat/lng coordinates:
Calculate Haversine distance between SellFi coordinates and KBO address
(geocode KBO address using a free geocoder like Nominatim/OSM if needed).

- Distance ≤ 30 metres → likely same venue → score as 80% (review queue)
- Distance 30–100 metres → possible same venue → score as 72% (review queue)
- Distance > 100 metres → different venue

This catches cases where the address was written completely differently but
the physical location is the same. Common with renovated buildings.

**Method 3 — Name Matching (Last resort, always review queue only)**

For records where both Method 1 and Method 2 fail:
Compare venue name from SellFi against KBO business name using
`rapidfuzz.fuzz.partial_ratio`.

- Score ≥ 80% → possible match → always route to **review queue** (never auto-match)
- Never auto-match on name only — common names like "Café De Kroon" appear dozens
  of times. Name matching is a signal for human review, not a confidence score.

---

### Stage 4 OSM Matching — Same Architecture as KBO

Stage 4 uses an identical three-method waterfall structure to Stage 2, applied to
the OSM cache instead of KBO. Both stages share the same blocking strategy (postcode),
the same fuzzy library (`rapidfuzz.fuzz.token_sort_ratio`), and the same threshold
bands (85/70).

**Key difference from KBO:** OSM nodes are crowd-sourced — only 28.6% originally
carried `addr:postcode` tags, vs 100% of KBO records. This is solved by
`derive_postcodes()` in `osm_query.py`, which assigns each untagged node the
postcode of the nearest Belgian centroid (pgeocode offline dataset). After enrichment,
100% of OSM nodes are in the postcode index and reachable by Methods 1 and 2.

**`normalise_name()` in `utils/normalise.py`:**
A companion function to `normalise_address()` used in Stage 4 Method 2 (name fuzzy).
Applies `unidecode` + lowercase + strip non-alphanumeric characters + collapse spaces.
Does **not** expand street abbreviations (`str.` → `straat`) — those only make sense
for addresses, not venue names.

```python
normalise_name("L'Amnézia")         # → "l amnezia"
normalise_name("Café De Kroon")     # → "cafe de kroon"
normalise_name("Brasserie & Co.")   # → "brasserie co"
normalise_name("'t Staminee")       # → "t staminee"
```

---

## 7. Decision Tree — All Scenarios

After Stage 2-3-4, every record has a combination of source statuses.
This table defines what each combination means and which output list it goes to.

| ID | Scenario | Contract | GM (SellFi) | KBO | OSM | GM API | Output |
|----|----------|----------|-------------|-----|-----|--------|--------|
| **F1** | Real venue, unknown to system | Missing | Null | Active | Missing | Open | Import batch — Critical |
| **F2** | 3-source confirmed new venue | Missing | Null | Active | Mapped | Open | Import batch — Critical |
| **F3** | KBO+OSM confirmed, no GM listing | Missing | Null | Active | Mapped | Not found | Import batch — High |
| **A1** | Existing SellFi venue, fully confirmed | Any | Operational | Active | Mapped | No call | Confirmed active — no action |
| **A2** | Existing SellFi venue, KBO only | Any | Operational | Active | Missing | No call | Confirmed active — no action |
| **B1** | Venue closed, SellFi not updated | Blank | Closed | Inactive | Missing | No call | Archive queue — High |
| **B2** | Conflict: KBO closed, GM open | Blank | Operational | Inactive | Missing | No call | Rep review — investigate restructure |
| **C1** | Legal restructure — old entity in SellFi | Blank | Operational | Inactive (old) + Active (new at same address) | Mapped | No call | Rep review — update KBO number |
| **C2** | Possible restructure, uncertain | Blank | Operational | Inactive | Mapped | No call | Rep review — check manually |
| **I1** | Confirmed Immo lease | Immo | Operational | Active | Mapped | No call | IMMO_EXCLUDE — never prospect |
| **I2** | Possible Immo — contract blank | Unknown | Operational | Active | Mapped | No call | Proceed with IMMO_UNKNOWN flag |

---

## 8. Output Specifications

All output CSVs should contain the **full set of columns** from the pipeline
state at the end, not just a subset. This makes it easy to investigate any record.

Minimum columns in all outputs:
```
poc_id, venue_name, country, market, postcode, street_name, house_number,
city, cluster, account_type, sellfi_status, contract_type, gm_status,
lat, lng, phone, pipeline_tag, review_flag, confidence_score,
possible_duplicate, kbo_enterprise_number, kbo_nace_code, kbo_match_score,
osm_found, place_id, confidence_level, immo_flag, notes
```

The `notes` column should contain a human-readable explanation of why the record
received its tag. Example: "KBO match score 94% — auto-matched. OSM amenity=bar
found at 23m. No SellFi record — new prospect."

---

## 9. How to Run

### Option A — Run all stages at once
```bash
cd antwerp_pilot/
python scripts/run_pipeline.py
```

### Option B — Run stage by stage (recommended for first run)
```bash
python scripts/stage0_special_cases_handling.py
python scripts/stage2_kbo_match.py
python scripts/stage4_osm_check.py
python scripts/stage5a_gm_validate.py  # only if you have Google API key
python scripts/stage5b_phone_enrichment.py  # optional
python scripts/stage6_output.py
```

Each script reads from the previous stage's output in `data/processed/` and writes
its own output there. If a stage fails, you can re-run it without rerunning
everything before it.

### Option C — Test with sample data first
Before running on the full SellFi export, test with a small sample:
```bash
python scripts/run_pipeline.py --sample 50
```
This runs the full pipeline on the first 50 records only. Validates the logic
without waiting for the full run and without burning API credits.

---

## 10. What to Ask Claude Code to Build

Copy-paste these prompts to Claude Code in order. Each prompt builds one part.

---

**Prompt 1 — Project setup:**
```
Create the folder structure defined in the README for the Antwerp pilot project.
Create requirements.txt with the listed dependencies.
Create a .gitignore that ignores .env, data/raw/, data/processed/, and output/.
Create an empty .env file with a placeholder for GOOGLE_PLACES_API_KEY.
```

---

**Prompt 2 — Normalisation utility:**
```
Create scripts/utils/normalise.py.
It should contain a function called normalise_address(street, house_number, postcode)
that applies all the normalisation rules defined in Section 6 of the README:
lowercase, unidecode, expand abbreviations (str→straat, av→avenue, etc.),
standardise bus/box/apt notation, remove punctuation, collapse spaces, strip whitespace.
Return a single normalised string: "{street_normalised} {house_number_normalised} {postcode}".
Include unit tests at the bottom of the file with the before/after examples from the README.
```

---

**Prompt 3 — KBO preparation helper:**
```
Create scripts/prepare_kbo.py.
Write a script that fetches KBO data from CBEAPI.be (https://cbeapi.be) for:
  - NACE codes: 5630, 5610, 5510, 9311
  - Postcodes: 2000, 2018, 2020, 2030, 2040, 2050, 2060, 2100, 2140, 2170, 2180, 2600, 2610, 2660
  - Include both Active and Stopped status records (Stopped needed for sub-check in Stage 2b)
The script should:
1. Call the CBEAPI.be API for each NACE code + postcode combination
2. Combine all results into one dataframe
3. Deduplicate on enterprise_number
4. Select and standardise columns to: enterprise_number, status, start_date, stop_date,
   street_name, house_number, postcode, city, nace_code
5. Apply normalise_address() from utils/normalise.py to create an address_normalised column
6. Write to data/raw/kbo_antwerp.csv
Log count per NACE code, count per postcode, count Active vs Stopped.
```

---

**Prompt 4 — Stage 0:**
```
Create scripts/stage0_special_cases_handling.py following the Stage 0 specification
in Section 5 of the README exactly.
The SellFi export columns are: POC Number, POC Name, Country, Zip/Postal Code,
Street Name, House Number, City, POC Cluster, Account Type, Status,
Contract Type, GoogleMap Status, Geolocation (Latitude), Geolocation (Longitude),
Phone Number.
Rename to snake_case as specified. Add market, pipeline_tag, review_flag,
confidence_score columns. Normalise sellfi_status. Filter to Antwerp postcodes.
Apply normalise_address() to create address_normalised.
Log all counts to console.
```

---

---

**Prompt 5 — Fuzzy matching (Stage 2):**
```
Create scripts/stage2_kbo_match.py and scripts/utils/fuzzy_match.py.
The fuzzy_match.py utility should implement the three matching methods from
Section 6 of the README using rapidfuzz.fuzz.token_sort_ratio.
stage2_kbo_match.py should:
1. Load SellFi records from stage0 output and KBO from data/raw/kbo_antwerp.csv
2. Group both by postcode for blocking
3. For each SellFi record, find the best KBO match within the same postcode
4. Apply the 85/70 thresholds to assign KBO_ACTIVE, KBO_REVIEW, KBO_NOT_FOUND
5. Run Step 3b sub-check on KBO_NOT_FOUND records
6. Add kbo_enterprise_number, kbo_nace_code, kbo_match_score columns
7. Log counts per tag and save to data/processed/stage2_kbo_matched.csv
```

---

**Prompt 7 — OSM check (Stage 4):**
```
Create scripts/stage4_osm_check.py and scripts/utils/osm_query.py.

osm_query.py should contain a function load_osm_cache(filepath) that reads
a GeoJSON file exported from overpass-turbo.eu and converts it to a list of
{lat, lng, name, amenity} dicts. This is the pre-downloaded OSM cache.

stage4_osm_check.py should:
1. Check if data/processed/osm_antwerp_cache.json exists. If not, print instructions:
   "Please download the OSM cache manually from overpass-turbo.eu using the query in README.md
   and save as data/processed/osm_antwerp_cache.json"
2. Load the OSM cache using osm_query.load_osm_cache()
3. For each record from Stage 2 that needs OSM check (not IMMO_EXCLUDE,
   KBO_INACTIVE, KBO_WRONG_NACE), find the nearest OSM amenity using Haversine distance
4. If OSM amenity found within 50 metres → OSM_FOUND, else OSM_MISSING
5. Apply the combined tag logic:
   KBO_ACTIVE + OSM_FOUND → CONFIRMED_ACTIVE
   KBO_ACTIVE + OSM_MISSING → KBO_ONLY
   KBO_MISSING + OSM_FOUND → KBO_MISSING_OSM_FOUND (high-confidence new prospect)
   KBO_MISSING + OSM_MISSING → KBO_MISSING_OSM_MISSING (needs spot-check)
6. Add columns: osm_found (bool), osm_distance_m (float), osm_name (str)
7. Save to data/processed/stage4_osm_checked.csv. Log all tag counts.
```

---

---

**Prompt 8 — Stage 5 — DEFERRED (not built in pilot):**
```
Stage 5a (Google Maps validation) and Stage 5b (phone enrichment) are NOT built
in the Antwerp pilot. They are deferred to after budget approval.
Do not create stage5a_gm_validate.py or stage5b_phone_enrichment.py yet.
The pipeline runs Stages 0–4 and 6 only. The final input to Stage 6 is the
output of Stage 4 (data/processed/stage4_osm_checked.csv).
```

---

**Prompt 9 — Final output (Stage 6):**
```
Create scripts/stage6_output.py.
The input is data/processed/stage4_osm_checked.csv (Stage 4 output — no Stage 5 in pilot).
Route all records to the four output CSVs as specified in Stage 6 of the README.
Output list 2 (SellFi import batch) should contain KBO_MISSING_OSM_FOUND and
KBO_MISSING_OSM_MISSING records — these are the new prospect candidates.
Calculate and print ALL metrics defined in the pipeline_summary.txt template in the README,
including all 5 success metrics (Baseline-01/02/03, METRIC-01 through METRIC-05).
Write the full summary to both console and output/pipeline_summary.txt.
Include the filled-in stakeholder narrative template at the bottom of the summary file.
```

---

**Prompt 10 — Master runner:**
```
Create scripts/run_pipeline.py that runs stages 0, 3, 4, and 6 in order.
(Stage 5 is not in the pilot — skip it entirely.)
Add a --sample N flag that runs on only the first N records (for testing).
Add a --skip-kbo flag that skips stage 3 (uses existing stage0 output, for re-runs
where KBO data hasn't changed).
Check at startup that all required input files exist:
  data/raw/sellfi_full/sellfi_export.csv  (produced by prepare_sellfi.py)
  data/raw/kbo_antwerp.csv
  data/processed/osm_antwerp_cache.json
If any are missing, print clear instructions for where to get each file.
Print timing for each stage and total runtime at the end.
After each stage, print: "Stage X complete: N records processed, top tag: [tag] ({pct}%)"
```

---

## 11. API Keys and Credentials

### Google Places API — NOT NEEDED FOR THE PILOT

Stage 5 (the only stage that calls the Google Places API) is deferred to after
budget approval. You do not need a Google API key to run the Antwerp pilot.

When Stage 5 is eventually built, you will need to:
1. Go to https://console.cloud.google.com
2. Create a project, enable "Places API", create a restricted API key
3. Add to `.env`: `GOOGLE_PLACES_API_KEY=AIza...`
4. Estimated pilot cost when Stage 5 runs: ~$3–7 (within Google's $200 free monthly credit)

### KBO / CBEAPI.be
No API key needed. CBEAPI.be is a free public service.
URL: https://cbeapi.be

### OSM Overpass Turbo
No API key needed. Manual export from the web UI.
URL: https://overpass-turbo.eu

**OSM export steps (do this before running Stage 4):**
1. Go to https://overpass-turbo.eu
2. Paste and run this query:
```
[out:json];
area[name="Antwerpen"]->.a;
(
  node[amenity=bar](area.a);
  node[amenity=pub](area.a);
  node[amenity=cafe](area.a);
  node[amenity=restaurant](area.a);
);
out body;
```
3. Click **Export → Download as GeoJSON**
4. Save the file as `data/processed/osm_antwerp_cache.json`

---

## 12. Known Limitations for the Pilot

**What the pilot will NOT cover — by design:**

1. **Stage 5 (Google Maps new API calls)** — explicitly excluded. `KBO_MISSING_OSM_FOUND`
   records go into the discovery list based on KBO + OSM evidence alone. `KBO_MISSING_OSM_MISSING`
   records go to the manual spot-check queue. GM validation and phone enrichment happen
   after budget approval.

2. **NL / KVK matching** — pilot is BE only. KVK API integration is Phase 2.

3. **Competitor detection** — `current_brewer` field analysis is not in this pilot.

4. **Volume model scoring** — new venues from KBO cannot be scored by the existing ML
   volume model (it requires a SellFi record). New venues are tagged `VOLUME_UNKNOWN`.

5. **Full Immo blacklist** — the pilot relies on `Contract Type` in the SellFi export only.
   Most Antwerp records will be `IMMO_UNKNOWN` — this is expected and documented.

**Interpreting the results:**

`KBO_MISSING` does not mean every venue is definitely a new prospect. Some operate
informally, have moved, or have wrong addresses in SellFi. The manual spot-check of
the top 20–30 `KBO_MISSING_OSM_MISSING` records calibrates the false-positive rate
and gives the pilot credibility with stakeholders.

The Visibility % is a floor. KBO NACE 5610/5630/5510/9311 includes some venues that
are not beer-relevant. The spot-check will indicate how much adjustment is needed.

**The pilot's job is to produce the numbers that justify Stage 5 budget — not to
produce a production-ready prospect list.** The discovery list it generates is
directional evidence, not a final import batch.

---

*README version: May 2026 | Adjusted to Pilot Plan tab — Stages 0–4 only, zero budget,
14 Antwerp postcodes, NACE 5630+5610+5510+9311, Stage 5 deferred to post-budget approval.*
