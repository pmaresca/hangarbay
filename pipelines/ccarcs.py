"""Import Transport Canada's Canadian Civil Aircraft Register (CCARCS) as ca_aircraft.

    hangar import-ccarcs ~/Downloads/ccarcsdb

Copies the dump to sources/ccarcs/ (so `hangar publish` can rebuild the table
after `make clean`), writes publish/ca_aircraft.parquet and its metadata, and
refreshes an existing registry.duckdb: the ca_aircraft table, its make/model ->
ICAO mapping (ca_make_model_icao) and, once aircraft_types is imported, the
ca_aircraft_sized view.
"""

import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import pyarrow as pa
import pyarrow.parquet as pq
from rich.console import Console

from hangarbay.ccarcs import CURR_FILE, OWNR_FILE, read_ccarcs

console = Console()

TABLE_NAME = "ca_aircraft"
SOURCE_PAGE = "https://wwwapps.tc.gc.ca/saf-sec-sur/2/ccarcs-riacc/"
SOURCE_RELDIR = Path("sources") / "ccarcs"
LAYOUT_FILE = "carslayout.txt"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def refresh_duckdb(duckdb_path: Path, parquet_path: Path, data_root: Path, quiet: bool = False) -> int:
    """Replace ca_aircraft in an existing database and rebuild its mapping. Returns row count."""
    import duckdb

    from pipelines.type_mapping import build_ca_mapping, create_size_views

    conn = duckdb.connect(str(duckdb_path))
    try:
        conn.execute(
            f"CREATE OR REPLACE TABLE {TABLE_NAME} AS "
            f"SELECT * FROM read_parquet('{parquet_path.as_posix()}')"
        )
        conn.execute(f"CREATE INDEX IF NOT EXISTS idx_{TABLE_NAME}_mark ON {TABLE_NAME}(mark)")
        build_ca_mapping(conn, data_root, quiet=quiet)
        create_size_views(conn)
        return conn.execute(f"SELECT COUNT(*) FROM {TABLE_NAME}").fetchone()[0]
    finally:
        conn.close()


def import_ccarcs(
    source_dir: Path,
    data_root: Path = Path("data"),
    quiet: bool = False,
    refresh_db: bool = True,
) -> Path:
    """Import a CCARCS dump folder (carscurr.txt, carsownr.txt). Returns the Parquet path."""
    source_dir = Path(source_dir).expanduser()
    say = (lambda msg: None) if quiet else console.print

    say(f"[cyan]Parsing {source_dir}...[/cyan]")
    df = read_ccarcs(source_dir)
    say(f"[green]✓ Parsed {len(df):,} Canadian aircraft "
        f"({int(df['is_registered'].sum()):,} currently registered)[/green]")

    # Keep a copy for provenance and for rebuilding after `make clean`
    saved_dir = data_root / SOURCE_RELDIR
    saved_dir.mkdir(parents=True, exist_ok=True)
    files = {}
    for name in (CURR_FILE, OWNR_FILE, LAYOUT_FILE):
        src = source_dir / name
        if not src.exists():
            continue
        dest = saved_dir / name
        if src.resolve() != dest.resolve():
            shutil.copy2(src, dest)
        files[name] = {"sha256": _sha256(dest), "size_bytes": dest.stat().st_size}

    publish_dir = data_root / "publish"
    publish_dir.mkdir(parents=True, exist_ok=True)
    parquet_path = publish_dir / f"{TABLE_NAME}.parquet"
    pq.write_table(pa.Table.from_pandas(df, preserve_index=False), parquet_path)
    say(f"[green]✓ Wrote {parquet_path.name}[/green]")

    modified = df["modified_date"].dropna()
    meta_dir = publish_dir / "_meta"
    meta_dir.mkdir(exist_ok=True)
    with open(meta_dir / f"{TABLE_NAME}.json", "w") as f:
        json.dump({
            "source_page": SOURCE_PAGE,
            "source_dir": str(SOURCE_RELDIR),
            "files": files,
            "imported_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "row_count": len(df),
            "registered_count": int(df["is_registered"].sum()),
            "latest_record_modified": modified.max().date().isoformat() if len(modified) else None,
        }, f, indent=2)

    if not refresh_db:
        return parquet_path
    duckdb_path = publish_dir / "registry.duckdb"
    if duckdb_path.exists():
        rows = refresh_duckdb(duckdb_path, parquet_path, data_root, quiet=quiet)
        say(f"[green]✓ Refreshed {TABLE_NAME} in {duckdb_path.name} ({rows:,} rows)[/green]")
    else:
        say(f"[dim]{duckdb_path.name} not built yet; it will include {TABLE_NAME} "
            f"on the next 'hangar publish'[/dim]")
    return parquet_path


def restore_ca_aircraft(data_root: Path = Path("data"), quiet: bool = False) -> Optional[Path]:
    """Rebuild publish/ca_aircraft.parquet from sources/ccarcs/ if it's missing."""
    if (data_root / "publish" / f"{TABLE_NAME}.parquet").exists():
        return None
    saved = data_root / SOURCE_RELDIR
    if not (saved / CURR_FILE).exists():
        return None
    if not quiet:
        console.print(f"[cyan]Restoring {TABLE_NAME} from {SOURCE_RELDIR}...[/cyan]")
    return import_ccarcs(saved, data_root=data_root, quiet=quiet, refresh_db=False)
