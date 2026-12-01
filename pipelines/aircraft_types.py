"""Import the FAA Aircraft Characteristics Database (ACD) as the aircraft_types table.

The ACD isn't part of the registry zip and its download link on faa.gov changes
between releases, so it's imported from a local file rather than fetched:

    hangar import-acd ~/Downloads/aircraft_data.xlsx

The import writes publish/aircraft_types.parquet (picked up by every later
`hangar publish`) and refreshes the table in an existing registry.duckdb so it's
queryable straight away.
"""

import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
from rich.console import Console

from hangarbay.aircraft_types import read_acd_excel
from hangarbay.schemas import aircraft_types_schema, schema_hash
from pipelines.type_mapping import create_size_views

console = Console()

ACD_SOURCE_PAGE = "https://www.faa.gov/airports/engineering/aircraft_char_database/"
TABLE_NAME = "aircraft_types"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_aircraft_types_table(xlsx_path: Path) -> pa.Table:
    """Parse the ACD workbook into an Arrow table matching aircraft_types_schema."""
    df = read_acd_excel(xlsx_path)
    table = pa.Table.from_pandas(df, preserve_index=False)
    return table.cast(aircraft_types_schema, safe=False)


def refresh_duckdb_table(duckdb_path: Path, parquet_path: Path) -> int:
    """Replace aircraft_types in an existing DuckDB database. Returns the row count.

    Also (re)creates the aircraft_sized / iata_type_sizes views when their mapping tables exist.
    """
    import duckdb

    conn = duckdb.connect(str(duckdb_path))
    try:
        conn.execute(
            f"CREATE OR REPLACE TABLE {TABLE_NAME} AS "
            f"SELECT * FROM read_parquet('{parquet_path.as_posix()}')"
        )
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_{TABLE_NAME}_icao_code ON {TABLE_NAME}(icao_code)"
        )
        create_size_views(conn)
        return conn.execute(f"SELECT COUNT(*) FROM {TABLE_NAME}").fetchone()[0]
    finally:
        conn.close()


def import_acd(xlsx_path: Path, data_root: Path = Path("data"), quiet: bool = False) -> Path:
    """Import an ACD workbook into data_root.

    Steps:
      1. Copy the workbook to data_root/sources/acd/ (provenance; kept out of raw/,
         which is reserved for date-named registry snapshots)
      2. Parse and write data_root/publish/aircraft_types.parquet
      3. Write data_root/publish/_meta/aircraft_types.json
      4. If data_root/publish/registry.duckdb exists, refresh the table in place

    Returns:
        Path to the written Parquet file.
    """
    xlsx_path = Path(xlsx_path).expanduser()
    if not xlsx_path.exists():
        raise FileNotFoundError(f"ACD workbook not found: {xlsx_path}")

    say = (lambda msg: None) if quiet else console.print

    sha256 = _sha256(xlsx_path)
    source_dir = data_root / "sources" / "acd"
    source_dir.mkdir(parents=True, exist_ok=True)
    raw_copy = source_dir / f"{sha256[:12]}_{xlsx_path.name}"
    if not raw_copy.exists():
        shutil.copy2(xlsx_path, raw_copy)
    say(f"[cyan]Parsing {xlsx_path.name}...[/cyan]")

    table = build_aircraft_types_table(xlsx_path)
    say(f"[green]✓ Parsed {table.num_rows} aircraft types[/green]")

    publish_dir = data_root / "publish"
    publish_dir.mkdir(parents=True, exist_ok=True)
    parquet_path = publish_dir / f"{TABLE_NAME}.parquet"
    pq.write_table(table, parquet_path)
    say(f"[green]✓ Wrote {parquet_path.name}[/green]")

    last_updates = [d for d in table.column("last_update").to_pylist() if d is not None]
    metadata = {
        "source_page": ACD_SOURCE_PAGE,
        "source_filename": xlsx_path.name,
        "raw_copy": str(raw_copy.relative_to(data_root)),
        "sha256": sha256,
        "imported_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "row_count": table.num_rows,
        "latest_row_update": max(last_updates).isoformat() if last_updates else None,
        "schema_hash": schema_hash(aircraft_types_schema),
    }
    meta_dir = publish_dir / "_meta"
    meta_dir.mkdir(exist_ok=True)
    with open(meta_dir / f"{TABLE_NAME}.json", "w") as f:
        json.dump(metadata, f, indent=2)

    duckdb_path = publish_dir / "registry.duckdb"
    if duckdb_path.exists():
        rows = refresh_duckdb_table(duckdb_path, parquet_path)
        say(f"[green]✓ Refreshed {TABLE_NAME} in {duckdb_path.name} ({rows} rows)[/green]")
    else:
        say(f"[dim]{duckdb_path.name} not built yet; it will include {TABLE_NAME} "
            f"on the next 'hangar publish'[/dim]")

    return parquet_path
