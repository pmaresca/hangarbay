# Hangarbay

**Stop struggling with aircraft registry data.** Get clean, queryable registration, type and size tables in seconds.

Hangarbay downloads, normalizes and indexes public aircraft registries and reference data so you can skip straight to analysis. No more hunting for files to download, joining fragmented tables or decoding cryptic lookup relationships: look up a tail number, list an operator's fleet, or ask which aircraft are a given ICAO size, with SQL, pandas or the command line.

It started with the [FAA aircraft registry](https://www.faa.gov/licenses_certificates/aircraft_certification/aircraft_registry/releasable_aircraft_download) and is growing to cover more sources:

| Source | What it adds | How to load it |
|---|---|---|
| [FAA aircraft registry](https://www.faa.gov/licenses_certificates/aircraft_certification/aircraft_registry/releasable_aircraft_download) (US) | ~320,000 registrations, owners, make/model and engine reference | `hangar update` |
| [Transport Canada register](https://wwwapps.tc.gc.ca/Saf-Sec-Sur/2/CCARCS-RIACC/DDZip.aspx) (Canada) | ~35,000 registrations with make/model, status and Mode S | `hangar import-ccarcs` |
| [FAA Aircraft Characteristics Database](https://www.faa.gov/airports/engineering/aircraft_char_database/) | Dimensions, ICAO code letter, ADG, TDG and wake category for ~390 types | `hangar import-acd` |
| Bundled type mappings | Registry make/model → ICAO type designator; IATA equipment codes → ICAO | built in |

Together they answer questions no single source does, such as "what size is N102DN?", "which of Air Canada's aircraft are code E?" or "what ICAO types does IATA `32S` cover?".

It's built for researchers, data journalists, aviation analysts and airport operations teams who need fast, reliable and repeatable workflows. Adding another registry follows the same pattern as the existing ones; see [Adding a data source](#adding-a-data-source).

## Quick start

**Requirements:** Python 3.10+

### Python API (notebooks & scripts)

```python
# Install
pip install hangarbay

# One-time setup
import hangarbay as hb
hb.load_data()  # Downloads & processes the FAA registry to ~/.hangarbay/data/

# Optional sources
hb.import_acd("~/Downloads/aircraft_data.xlsx")  # aircraft types and sizes
hb.import_ccarcs()                               # Canadian register (downloads it)

# Look up aircraft
df = hb.search("N221LA")
df = hb.search("C-FXCA")   # Canadian registrations too

# Find fleets
fleet = hb.fleet("United Airlines")
fleet = hb.fleet("LAPD|Los Angeles Police", state="CA")
fleet = hb.fleet("Air Canada|Westjet", size="D-E")   # by ICAO size

# Custom SQL
df = hb.query("""
    SELECT maker, COUNT(*) as count
    FROM aircraft_decoded
    WHERE year_mfr > 2020
    GROUP BY maker
    ORDER BY count DESC
""")

# Check data age
info = hb.status()
print(f"Data is {info['age_days']} days old")
```

### Command-line interface

```bash
# Install
pip install hangarbay

# Build the core database from the FAA registry (< 1 minute, depending on your connection)
hangar update     # Download, normalize and publish (in one step); also refreshes imported sources

# Or run steps individually
hangar fetch      # Download FAA data
hangar normalize  # Parse to typed Parquet tables
hangar publish    # Build DuckDB + SQLite FTS indexes

# Optional sources
hangar import-acd ~/Downloads/aircraft_data.xlsx   # aircraft types and sizes (see below)
hangar import-ccarcs                               # Canadian register (downloads it)

# Check data status and age
hangar status

# Start querying!
hangar search N757AF
hangar search C-FXCA
hangar fleet "Delta" --size E
hangar sql "SELECT COUNT(*) FROM aircraft"
```

## What this does

Hangarbay downloads registry and reference data, normalizes it into typed tables and provides fast SQL querying:

- **US registrations** (FAA): ~320,000 aircraft with owner and address information, 94,000+ make/model references and 4,700+ engine specifications
- **Canadian registrations** (Transport Canada): ~35,000 aircraft with make/model, status, Mode S address and owner (optional)
- **ICAO type designators** for registry aircraft, mapped from free-text make/model, covering airline, business, GA, ag and warbird types
- **Size classes** (ICAO code letter, ADG, TDG, wake category) and dimensions by tail number or IATA equipment code, via the FAA Aircraft Characteristics Database (optional)
- **One query surface** across sources: `hangar search` and `hangar fleet` cover every imported registry
- **DuckDB** for analytical SQL queries (sub-second on 300K+ rows)
- **SQLite FTS5** for full-text search by owner name or address
- **Parquet** files for efficient columnar storage
- **Data lineage tracking** with SHA256 checksums and version metadata
- **Shared data directory** at `~/.hangarbay/data/` - works from any project or notebook

### Keeping data current

`hangar update` (and `hb.load_data()`) always refreshes the FAA registry, and also refreshes any optional source you've imported before, so a FAA-only install stays FAA-only:

- **Canadian register**: re-downloaded and re-imported with your saved owner setting; an identical download is reported as unchanged
- **FAA Aircraft Characteristics Database**: kept as it is (its download link changes with each release); `hangar status` shows when you imported it and how to update it by hand

If an optional source fails to download, `update` warns and keeps the previous copy; the FAA update still completes. `hangar update --only faa` skips the optional sources, and `--only ca` refreshes just Canada (then republishes). `hangar status` lists every imported source and its age.

## Features

### Registration lookup
Look up any aircraft registration with decoded status codes and human-readable output. US N-numbers come from the FAA registry; Canadian registrations (`C-FXCA`, `CGTAT`) from the Transport Canada register once it's imported:

```bash
hangar search N221LA
```

```
Aircraft Registration: N221LA

Owner: LAPD AIR SUPPORT DIVISION
Address: 555 RAMIREZ ST SPC 475
Location: LOS ANGELES, CA 90012

  Make & Model:           AIRBUS HELICOPTERS INC AS350B3
  ICAO Type:              not mapped (see 'hangar map-types')
  Year Manufactured:      2014
  Serial Number:          7900
  Registration Status:    Valid
  Certificate Type:       Standard Airworthiness - Normal
  Certificate Issue:      Jun 15, 2015
  Status Date:            May 19, 2023
  Expiration:             Jun 30, 2028
  Mode S Code:            A1E5B3
```

For aircraft whose make/model maps to an ICAO type, the output also shows the type, its IATA codes and, once `aircraft_types` is imported, its size:

```
  Make & Model:           AIRBUS A321-211
  ICAO Type:              A321
  IATA Codes:             321, 32B  group codes: 32S
  Size:                   ICAO code C, ADG III, TDG 3, wake Medium
  Wingspan:               117.5 ft (35.8 m)
  Length:                 146 ft
  Tail Height:            39.7 ft
  MTOW:                   200,621 lb
```

Group codes are IATA codes that also cover other types (`32S` is any A318/A319/A320/A321). `hb.search()` returns the same fields as columns: `icao_code`, `icao_match_source`, `iata_codes`, `iata_group_codes`, `icao_code_letter`, `adg`, `tdg`, `icao_wtc`, `wingspan_ft`, `wingspan_m`, `length_ft`, `tail_height_ft` and `mtow_lb`.

### Fleet search
Find all aircraft owned by a person or company:

```bash
# Search by owner name (case-insensitive)
hangar fleet "United Airlines"
hangar fleet "LAPD"
hangar fleet "NetJets"

# OR logic with pipe separator (great for finding multiple airlines)
hangar fleet "LAPD|Los Angeles Police"     # Either pattern matches
hangar fleet "Delta|American|United"       # Any of the three

# Filter by state
hangar fleet "Delta" --state GA

# Export to CSV
hangar fleet "Boeing" --export boeing_fleet.csv

# Limit results
hangar fleet "Cessna" --limit 20

# Filter by ICAO size (aerodrome reference code letter; needs `hangar import-acd`)
hangar fleet "Delta" --size E          # one letter
hangar fleet "Delta" --size C,D        # several
hangar fleet "Delta" --size C-E        # a range

# Filter by IATA aircraft type code
hangar fleet "Delta" --iata 32B        # A321
hangar fleet "Delta" --iata 32S,7M8    # A318/A319/A320/A321 or 737 MAX 8

# Combine them
hangar fleet "Delta|United" --iata 32S --size C --state GA

# Canadian register too, once imported (see below)
hangar fleet "Air Canada|Westjet" --size D-E
```

```python
hb.fleet("Delta", size="C-E")
hb.fleet("Delta", iata=["32B", "7M8"])
```

Once the make/model mapping is built, results include each aircraft's `icao_code`, plus `icao_code_letter` and `adg` once `aircraft_types` is imported. `--size` and `--iata` only match aircraft whose make/model maps to an ICAO type (see [Registry aircraft → ICAO type and size](#registry-aircraft--icao-type-and-size)). The registry doesn't record sub-variants like sharklets, so `--iata 32B` matches every A321, the same as the A321s in `32S`.

### SQL queries
Execute analytical queries with pretty output:

```bash
# Total aircraft
hangar sql "SELECT COUNT(*) FROM aircraft"

# Use decoded views for readable output
hangar sql "SELECT * FROM aircraft_decoded WHERE year_mfr > 2020 LIMIT 10"
hangar sql "SELECT * FROM owners_clean WHERE owner_name LIKE '%boeing%'" -i

# Top manufacturers
hangar sql "SELECT maker, COUNT(*) as count FROM aircraft 
  JOIN aircraft_make_model USING(mfr_mdl_code) 
  WHERE maker != '' GROUP BY 1 ORDER BY 2 DESC LIMIT 10"

# Lookup status codes
hangar sql "SELECT * FROM status_codes"

# Top states by registrations
hangar sql "SELECT state_std, COUNT(*) as count FROM owners 
  WHERE state_std != '' GROUP BY 1 ORDER BY 2 DESC LIMIT 10"

# Find all aircraft of a specific model (e.g., MD-11) across all owners
hangar sql "SELECT o.owner_name, COUNT(*) as count
  FROM aircraft_decoded a
  JOIN owners_clean o ON a.n_number = o.n_number
  WHERE a.model LIKE '%MD-11%'
  GROUP BY o.owner_name
  ORDER BY count DESC"
```

**Output Formats:**

```bash
# Pretty table (default)
hangar sql "SELECT * FROM status_codes LIMIT 3"

# JSON output (for APIs/scripts)
hangar sql "SELECT * FROM status_codes LIMIT 3" --output-format json

# CSV output (for Excel/spreadsheets)
hangar sql "SELECT * FROM status_codes LIMIT 3" --output-format csv
```

### Available tables

**US registry (FAA), built by `hangar update`:**
- **aircraft** - Current registration facts (N-number, serial, make/model, year, status)
- **registrations** - Canonical registration state (type, status, dates)
- **owners** - Owner records with raw and standardized addresses
- **owners_summary** - Aggregated ownership (co-owners, counts)
- **aircraft_make_model** - Make/model reference (Cessna 172, Boeing 737, etc.)
- **engines** - Engine specifications (manufacturer, horsepower, type)

**Decoded Views (Recommended):**
- **aircraft_decoded** - Aircraft with decoded status codes and joined make/model
- **owners_clean** - Simplified owner table (standardized fields only, decoded owner type)

**Reference Tables:**
- **status_codes** - Registration status code lookups
- **airworthiness_classes** - Airworthiness certificate class lookups  
- **owner_types** - Owner type code lookups

**Canadian registry (Transport Canada), built by `hangar import-ccarcs`:**
- **ca_aircraft** - One row per Canadian mark: make/model, status, Mode S, owner
- **ca_make_model_icao** - Canadian make/model → ICAO type designator

**Aircraft types and sizes, built by `hangar import-acd`:**
- **aircraft_types** - FAA Aircraft Characteristics Database, keyed by ICAO type designator (see below)

**Type mapping, built on every publish:**
- **make_model_icao** - US registry make/model → ICAO type designator
- **iata_aircraft_types** - IATA equipment code → ICAO type designator

**Sized views (once `aircraft_types` is imported):**
- **aircraft_sized** - US aircraft with ICAO type, code letter, ADG and dimensions, by tail number
- **ca_aircraft_sized** - The same for Canadian aircraft
- **iata_type_sizes** - IATA equipment codes rolled up to a size (or a size range for group codes)

### Aircraft characteristics (ICAO type, size and design groups)

Registries describe aircraft by free-text make/model (`AIRBUS A321-211`), not ICAO type designators or dimensions. The FAA's [Aircraft Characteristics Database](https://www.faa.gov/airports/engineering/aircraft_char_database/) (ACD) fills that in for about 390 common types: wingspan, length, tail height, MTOW, approach category (AAC), Airplane Design Group (ADG), Taxiway Design Group (TDG) and wake categories.

The ACD's download link changes between releases, so download the .xlsx from the FAA page and import it:

```bash
hangar import-acd ~/Downloads/aircraft_data.xlsx
```

```python
hb.import_acd("~/Downloads/aircraft_data.xlsx")
```

This writes `aircraft_types.parquet`, refreshes the table in an existing `registry.duckdb`, and is kept on every later `hangar publish`. A copy of the source workbook and its SHA256 are recorded under `sources/acd/` and `publish/_meta/aircraft_types.json`. If `publish/` is wiped (for example by `make clean`), the next `hangar publish` rebuilds the table from the most recently imported workbook in `sources/acd/`.

Columns are snake_cased versions of the ACD's (`adg`, `tdg`, `aac`, `icao_wtc`, `mtow_lb`, ...), plus:

- **wingspan_ft** - the with-winglets/sharklets span when the ACD has one, otherwise the without
- **wingspan_m** - the same in metres
- **icao_code_letter** - ICAO aerodrome reference code letter (A-F) derived from wingspan. ADG is the FAA equivalent, but it also considers tail height, so the two can differ for a few types.

```bash
hangar sql "SELECT icao_code, model_faa, adg, icao_code_letter, wingspan_m FROM aircraft_types WHERE icao_code IN ('A321', 'B738', 'B77W')"
```

### Registry aircraft → ICAO type and size

Every `hangar publish` maps the registry's make/model text to ICAO type designators (`AIRBUS S A S` / `A321-271NX` → `A21N`, `BOEING` / `737-8H4` → `B738`) in the `make_model_icao` table. Once `aircraft_types` is imported, the `aircraft_sized` view joins it all up by tail number:

```bash
hangar sql "SELECT n_number, model, icao_code, icao_code_letter, adg, wingspan_m FROM aircraft_sized WHERE n_number = '102DN'"
```

`n_number` is stored without the leading `N`.

Coverage targets the types in the FAA Aircraft Characteristics Database: airline, regional and business aircraft plus the common certificated GA, ag and warbird families (Cessna, Piper, Beech, Mooney, Cirrus, Diamond, Air Tractor, ...). With the December 2026 registry, about 64% of all registered aircraft and 76% of fixed-wing aircraft get a size. Helicopters, gliders, balloons, drones and most homebuilts aren't in the ACD and stay unsized, as do a few certificated types it leaves out (Piper J-3 Cub, Cessna 337, Maule M-7). `match_source` and `match_rule` show how each row was matched.

Matching runs in this order, first hit wins:

1. **Your overrides**: `data/sources/icao_type_overrides.csv`, if present
2. **Seed exceptions**: [`hangarbay/data/icao_type_exceptions.csv`](hangarbay/data/icao_type_exceptions.csv), exact model strings
3. **Rules**: ordered regexes in [`hangarbay/type_mapping.py`](hangarbay/type_mapping.py) for model families (Boeing customer codes, Airbus NEO suffixes, CL-600/BD-700 type certificates, ...)

Both CSVs use `maker_group,model,icao_code,note`, where `maker_group` is one of the groups in `MAKER_GROUPS` (`BOEING`, `CESSNA`, `GULFSTREAM`, ...) or `*`. After editing your overrides, rebuild the mapping and see what's still unmapped with:

```bash
hangar map-types
```

To improve the shared mapping, add a row to the seed CSV (or a rule for a whole family) plus a case in `tests/test_type_mapping.py`.

### IATA equipment codes → ICAO type and size

Schedules and airline ops data use IATA codes (`32B`, `7M8`, `E7W`) rather than ICAO designators. The `iata_aircraft_types` table maps them, one row per IATA/ICAO pair, because group codes cover several types (`32S` = A318/A319/A320/A321, `CRJ` = CRJ-100/200/700/900). The `iata_type_sizes` view rolls each code up to a size:

```bash
hangar sql "SELECT iata_code, icao_codes, icao_code_letter, icao_code_letter_min, icao_code_letter_max FROM iata_type_sizes WHERE iata_code IN ('32B', '32S', 'CRJ')"
```

`icao_code_letter` and `adg` are filled only when every type the code covers is in `aircraft_types` and they agree (`32S` → C). Codes that span sizes leave them empty and give the range instead (`CRJ` → B to C, `74F` → E to F).

The seed list ([`hangarbay/data/iata_icao_types.csv`](hangarbay/data/iata_icao_types.csv)) records where each row came from. To add or correct codes locally, put rows in `data/sources/iata_icao_overrides.csv` (`iata_code,icao_code,iata_name`) and run `hangar map-types`. Override rows replace all seed rows for that IATA code, so you can also narrow a group to your own fleet (e.g. `CRJ,CRJ9`).

### Canadian aircraft (Transport Canada register)

Transport Canada publishes the Canadian Civil Aircraft Register as a downloadable dump (`ccarcsdb`, with `carscurr.txt`, `carsownr.txt` and `carslayout.txt`). With no argument, `import-ccarcs` downloads the latest one and imports it; you can also point it at a folder you downloaded yourself:

```bash
hangar import-ccarcs                       # download the latest dump
hangar import-ccarcs ~/Downloads/ccarcsdb  # or import a local copy
```

```python
hb.import_ccarcs()
hb.import_ccarcs("~/Downloads/ccarcsdb")
```

The register is published under the Government of Canada's open data licence, shown on the [download page](https://wwwapps.tc.gc.ca/Saf-Sec-Sur/2/CCARCS-RIACC/DDZip.aspx). Downloading it means accepting that licence. In short: commercial use is allowed; reproductions must carry "Reproduced and distributed with the permission of the Government of Canada"; and the data may not be linked with other databases to identify individuals.

This writes the `ca_aircraft` table: one row per mark (`registration` is `C-FXCA`, `mark` is `FXCA`), with make, model, status, Mode S address (hex) and the primary owner. By default, owner names and cities are kept only for organizations, enough to link an aircraft to a fleet like Air Canada; for private individuals only `owner_type`, province and country are kept. To keep the owner data as published, import with `--include-private-owners` (`include_private_owners=True` in Python). The choice is remembered for later imports and rebuilds; `--omit-private-owners` switches back. Cancelled registrations are kept, with `is_registered = false`. The same make/model rules map each aircraft to an ICAO type (`ca_make_model_icao`), and the `ca_aircraft_sized` view adds its size once `aircraft_types` is imported:

```bash
hangar sql "SELECT registration, model, icao_code, icao_code_letter FROM ca_aircraft_sized WHERE owner_name = 'Air Canada' LIMIT 10"
```

`hangar search` and `hangar fleet` cover Canada too once it's imported:

```bash
hangar search C-FXCA                          # also CFXCA; shows type, IATA codes and size
hangar fleet "Air Canada" --size E            # fleet searches both registries by default
hangar fleet "Westjet" --registry ca --state AB   # --registry us|ca|all; provinces by code or name
```

Fleet results have `registry` (`FAA` or `TC`) and `registration` columns. Canadian rows are currently registered aircraft. Private owners only match if the register was imported with `--include-private-owners`.

Like the ACD, the dump is saved to `data/sources/ccarcs/` (with private owners' names and addresses blanked in the saved `carsownr.txt`, unless you chose to include them), kept on every `hangar publish` and rebuilt after `make clean`. A `ca_aircraft` table imported by an older hangarbay, which kept private owners' names, is rebuilt and redacted on the next `hangar publish` or `hangar map-types`. With the December 2026 dump, about 87% of currently registered aeroplanes over 5,700 kg get a size; ultralights and homebuilts, a large share of the Canadian register, mostly don't.

## Data quality

- **Type safety**: PyArrow schemas enforce correct data types (dates, integers, strings)
- **Address standardization**: Uppercase, state/ZIP normalization, whitespace cleanup
- **Deterministic IDs**: xxhash64 ensures consistent owner IDs across pipeline runs
- **File verification**: SHA256 checksums validate all downloads
- **Version tracking**: Manifest records schema versions and row counts for each snapshot

### Snapshot metadata

Each publish writes `data/publish/_meta/metadata.json`, a single record of where the current data came from:

| Field | Description |
|---|---|
| `metadata_version` | Version of this file's structure |
| `snapshot_date` | Date of the FAA snapshot (YYYY-MM-DD) |
| `download_timestamp` | When the FAA files were downloaded (UTC) |
| `source_urls` | URLs the files were downloaded from |
| `file_hashes` | SHA256, size and filename for each raw file |
| `normalized_at` / `published_at` | When the normalize and publish steps ran (UTC) |
| `row_counts` | Rows in each table |
| `schema_hashes` | Hash of each table schema |
| `databases` | Filename and size (MB) of the DuckDB and SQLite files |
| `previous_snapshot` | Date of the snapshot before this one, if any |

If the raw download manifest is missing (for example after `make clean-all`), publish still completes and prints a warning instead of writing this file.

## Architecture

Every source lands as Parquet in `data/publish/` and is loaded into one DuckDB database. The type mapping then ties each registry's make/model text to ICAO designators, which join to the size data.

```
FAA registry (MASTER, ACFTREF, ENGINE)        Transport Canada register    FAA ACD (.xlsx)
    ↓ fetch (SHA256 verified)                     ↓ import-ccarcs              ↓ import-acd
    ↓ normalize (PyArrow type casting)            ↓ (download or folder)       ↓
aircraft, owners, make/model, engines         ca_aircraft                  aircraft_types
          (Parquet)                             (Parquet)                    (Parquet)
          └──────────────────────────┬──────────────┴──────────────────────────┘
                                     ↓ publish
                     DuckDB (registry.duckdb) + SQLite FTS (owners)
                                     ↓ type mapping (make/model → ICAO, IATA → ICAO)
          aircraft_sized · ca_aircraft_sized · iata_type_sizes
                                     ↓
                            CLI / Python API / SQL
```

`hangar map-types` rebuilds just the type mapping (after editing override CSVs) without a full publish. Optional sources are copied to `data/sources/` when imported, so `make clean` followed by `hangar publish` brings them back.

## Adding a data source

New registries follow the pattern of the Canadian import:

1. **Parser** (`hangarbay/<source>.py`): read the published files into one row per aircraft with at least `registration`, `make`, `model` and a status flag. Keep it free of I/O beyond reading, so it's easy to test.
2. **Pipeline** (`pipelines/<source>.py`): download or read the source, save a copy to `data/sources/<source>/`, write `data/publish/<table>.parquet` plus `_meta/<table>.json` (file hashes, row counts), and a `restore_*` function so `publish` can rebuild it after `make clean`.
3. **Type mapping**: map the source's make/model to ICAO designators with the shared `TypeMapper` (see `build_ca_mapping` in `pipelines/type_mapping.py`) and add a `<table>_sized` view. New spellings usually need a rule or a seed exception plus a test case in `tests/test_type_mapping.py`.
4. **Search and fleet**: teach `canadian_mark`-style registration parsing and `build_fleet_query` about the new table.
5. **Licence**: note the source's terms in this README, and leave choices about personal data (such as private owners' names) to the user, with a conservative default.

## Development

To contribute or modify the code:

```bash
# Clone and install for development
git clone https://github.com/stiles/hangarbay.git
cd hangarbay
pip install -e ".[dev]"

# Run tests
make test

# Update data
make update       # or: hangar update

# Check data status
make status       # or: hangar status

# Full pipeline (individual steps)
make all          # fetch, normalize, publish, verify

# Individual steps
make fetch
make normalize
make publish

# Clean intermediate files
make clean        # removes data/interim/ and data/publish/
make clean-all    # also removes data/raw/ downloads
```

Neither target touches `data/sources/` (your ACD workbook and type-mapping override CSVs) or `data/reference/`.

## License

MIT

