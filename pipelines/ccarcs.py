"""Import Transport Canada's Canadian Civil Aircraft Register (CCARCS) as ca_aircraft.

    hangar import-ccarcs                      # download the latest dump and import it
    hangar import-ccarcs ~/Downloads/ccarcsdb # or import a folder you downloaded

The data is published under the Government of Canada's open data licence
(shown on the download page): reproductions must carry "Reproduced and
distributed with the permission of the Government of Canada", and the data
may not be linked with other databases to identify individuals.

Copies the dump to sources/ccarcs/ (so `hangar publish` can rebuild the table
after `make clean`), writes publish/ca_aircraft.parquet and its metadata, and
refreshes an existing registry.duckdb: the ca_aircraft table, its make/model ->
ICAO mapping (ca_make_model_icao) and, once aircraft_types is imported, the
ca_aircraft_sized view.
"""

import hashlib
import html
import io
import json
import re
import shutil
import tempfile
import zipfile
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
DOWNLOAD_URL = "https://wwwapps.tc.gc.ca/Saf-Sec-Sur/2/CCARCS-RIACC/DDZip.aspx"
DOWNLOAD_BUTTON = "ctl00$ContentPlaceHolder1$btnDownload"
SOURCE_RELDIR = Path("sources") / "ccarcs"
LAYOUT_FILE = "carslayout.txt"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download_form_fields(page_html: str) -> dict[str, str]:
    """Hidden ASP.NET fields of the download form, plus the Download button."""
    form = re.search(r'<form[^>]*id="form1".*?</form>', page_html, re.S | re.I)
    if not form:
        raise ValueError("CCARCS download page has no download form (has the page changed?)")
    fields = {
        name: html.unescape(value)
        for name, value in re.findall(
            r'<input[^>]*type="hidden"[^>]*name="([^"]+)"[^>]*value="([^"]*)"', form.group(0), re.I)
    }
    if "__VIEWSTATE" not in fields or DOWNLOAD_BUTTON not in form.group(0):
        raise ValueError("CCARCS download form is missing expected fields (has the page changed?)")
    fields[DOWNLOAD_BUTTON] = "Download"
    return fields


def extract_dump(zip_bytes: bytes, dest: Path) -> Path:
    """Extract the expected register files (and nothing else) from the downloaded zip."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(zip_bytes))
    except zipfile.BadZipFile as e:
        raise ValueError("CCARCS download wasn't a zip file (has the page changed?)") from e
    wanted = {CURR_FILE, OWNR_FILE, LAYOUT_FILE}
    dest.mkdir(parents=True, exist_ok=True)
    found = set()
    for info in archive.infolist():
        name = Path(info.filename).name  # ignore any folders in the archive
        if name.lower() in wanted and not info.is_dir():
            (dest / name.lower()).write_bytes(archive.read(info))
            found.add(name.lower())
    missing = {CURR_FILE, OWNR_FILE} - found
    if missing:
        raise ValueError(f"CCARCS zip is missing {sorted(missing)}")
    return dest


def download_ccarcs(dest: Path, timeout: int = 600, quiet: bool = False) -> Path:
    """Download the latest CCARCS dump from Transport Canada and extract it into dest."""
    import requests

    from hangarbay import __version__

    say = (lambda msg: None) if quiet else console.print
    session = requests.Session()
    session.headers["User-Agent"] = f"hangarbay/{__version__} (+https://github.com/stiles/hangarbay)"
    say(f"[cyan]Downloading the Canadian Civil Aircraft Register from {DOWNLOAD_URL}...[/cyan]")
    page = session.get(DOWNLOAD_URL, timeout=60)
    page.raise_for_status()
    response = session.post(DOWNLOAD_URL, data=download_form_fields(page.text), timeout=timeout)
    response.raise_for_status()
    extract_dump(response.content, dest)
    say(f"[green]✓ Downloaded {len(response.content) / 1e6:.1f} MB[/green]")
    return dest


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
    source_dir: Optional[Path] = None,
    data_root: Path = Path("data"),
    quiet: bool = False,
    refresh_db: bool = True,
) -> Path:
    """Import a CCARCS dump folder (carscurr.txt, carsownr.txt). Returns the Parquet path.

    With no source_dir, downloads the latest dump from Transport Canada first.
    """
    if source_dir is None:
        with tempfile.TemporaryDirectory(prefix="ccarcs-") as tmp:
            download_ccarcs(Path(tmp), quiet=quiet)
            return import_ccarcs(Path(tmp), data_root=data_root, quiet=quiet, refresh_db=refresh_db)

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
