"""Import Transport Canada's Canadian Civil Aircraft Register (CCARCS) as ca_aircraft.

    hangar import-ccarcs                      # download the latest dump and import it
    hangar import-ccarcs ~/Downloads/ccarcsdb # or import a folder you downloaded

Private owners' names and addresses are omitted by default (organizations
are kept, enough to link an aircraft to a fleet); --include-private-owners
keeps the owner data as published. The choice is remembered in
sources/ccarcs/settings.json for later imports and rebuilds.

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
import io
import json
import shutil
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import pyarrow as pa
import pyarrow.parquet as pq
from rich.console import Console

from html.parser import HTMLParser

from hangarbay.ccarcs import CURR_FILE, OWNR_FILE, parse_ccarcs, read_raw, redact_owners, write_owners

console = Console()

TABLE_NAME = "ca_aircraft"
SOURCE_PAGE = "https://wwwapps.tc.gc.ca/saf-sec-sur/2/ccarcs-riacc/"
DOWNLOAD_URL = "https://wwwapps.tc.gc.ca/Saf-Sec-Sur/2/CCARCS-RIACC/DDZip.aspx"
DOWNLOAD_BUTTON = "ctl00$ContentPlaceHolder1$btnDownload"
SOURCE_RELDIR = Path("sources") / "ccarcs"
LAYOUT_FILE = "carslayout.txt"
# Bump when ca_aircraft's columns or redaction change; older Parquet files are rebuilt
SCHEMA_MARKER_COLUMN = "owner_type"
SETTINGS_FILE = "settings.json"


def load_settings(data_root: Path) -> dict:
    """sources/ccarcs/settings.json: the owner choice and hashes of the last imported dump."""
    path = data_root / SOURCE_RELDIR / SETTINGS_FILE
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _load_include_private(data_root: Path) -> bool:
    return bool(load_settings(data_root).get("include_private_owners", False))


def dump_hashes(source_dir: Path) -> dict[str, str]:
    """SHA256 of the register files in a dump folder, as published (before any redaction)."""
    return {name: _sha256(source_dir / name) for name in (CURR_FILE, OWNR_FILE)
            if (source_dir / name).exists()}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


class _FormInputs(HTMLParser):
    """Collect <input> name/value/type inside the form with id="form1", in any attribute order."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_form = False
        self.found_form = False
        self.inputs: list[dict] = []

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "form" and a.get("id") == "form1":
            self.in_form = self.found_form = True
        elif tag == "input" and self.in_form:
            self.inputs.append(a)

    def handle_endtag(self, tag):
        if tag == "form":
            self.in_form = False


def download_form_fields(page_html: str) -> dict[str, str]:
    """Hidden ASP.NET fields of the download form, plus the Download button."""
    parser = _FormInputs()
    parser.feed(page_html)
    if not parser.found_form:
        raise ValueError("CCARCS download page has no download form (has the page changed?)")
    fields = {i["name"]: i.get("value", "") for i in parser.inputs
              if i.get("type", "").lower() == "hidden" and i.get("name")}
    names = {i.get("name") for i in parser.inputs}
    if "__VIEWSTATE" not in fields or DOWNLOAD_BUTTON not in names:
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
        # Base name only (ignores folders, including Windows-style "a\\b" paths)
        name = info.filename.replace("\\", "/").rsplit("/", 1)[-1].lower()
        if name in wanted and not info.is_dir():
            (dest / name).write_bytes(archive.read(info))
            found.add(name)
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
    if "html" in response.headers.get("content-type", "").lower():
        raise ValueError("Transport Canada returned a web page instead of the zip; "
                         "the download form may have changed")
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
    include_private_owners: Optional[bool] = None,
) -> Path:
    """Import a CCARCS dump folder (carscurr.txt, carsownr.txt). Returns the Parquet path.

    With no source_dir, downloads the latest dump from Transport Canada first.
    include_private_owners: keep private owners' names and addresses (default
    False); None reuses the choice from the previous import.
    """
    if include_private_owners is None:
        include_private_owners = _load_include_private(data_root)
    if source_dir is None:
        with tempfile.TemporaryDirectory(prefix="ccarcs-") as tmp:
            download_ccarcs(Path(tmp), quiet=quiet)
            return import_ccarcs(Path(tmp), data_root=data_root, quiet=quiet, refresh_db=refresh_db,
                                 include_private_owners=include_private_owners)

    source_dir = Path(source_dir).expanduser()
    say = (lambda msg: None) if quiet else console.print

    say(f"[cyan]Parsing {source_dir}...[/cyan]")
    source_hashes = dump_hashes(source_dir)
    # A rebuild from the saved (possibly redacted) copy keeps the original hashes
    if source_dir.resolve() == (data_root / SOURCE_RELDIR).resolve():
        source_hashes = load_settings(data_root).get("source_sha256", source_hashes)
    curr, owners = read_raw(source_dir)
    df = parse_ccarcs(curr, owners, include_private_owners=include_private_owners)
    say("[dim]Keeping private owners' names and addresses[/dim]" if include_private_owners
        else "[dim]Omitting private owners' names and addresses "
             "(use --include-private-owners to keep them)[/dim]")
    say(f"[green]✓ Parsed {len(df):,} Canadian aircraft "
        f"({int(df['is_registered'].sum()):,} currently registered)[/green]")

    # Keep a copy for provenance and for rebuilding after `make clean`. The owner
    # file is saved as published, or with private owners blanked (the default).
    saved_dir = data_root / SOURCE_RELDIR
    saved_dir.mkdir(parents=True, exist_ok=True)
    files = {}
    for name in (CURR_FILE, LAYOUT_FILE):
        src, dest = source_dir / name, saved_dir / name
        if not src.exists():
            dest.unlink(missing_ok=True)  # don't leave a file from an older dump behind
            continue
        if src.resolve() != dest.resolve():
            shutil.copy2(src, dest)
    saved_owners = saved_dir / OWNR_FILE
    if include_private_owners:
        if (source_dir / OWNR_FILE).resolve() != saved_owners.resolve():
            shutil.copy2(source_dir / OWNR_FILE, saved_owners)
    else:
        write_owners(redact_owners(owners), saved_owners)
    (saved_dir / SETTINGS_FILE).write_text(json.dumps({
        "include_private_owners": include_private_owners,
        # Hashes of the files as published, so `hangar update` can tell an unchanged download
        "source_sha256": source_hashes,
    }, indent=2) + "\n")
    for name in (CURR_FILE, OWNR_FILE, LAYOUT_FILE):
        if (saved_dir / name).exists():
            files[name] = {"sha256": _sha256(saved_dir / name),
                           "size_bytes": (saved_dir / name).stat().st_size}
    if not include_private_owners:
        files[OWNR_FILE]["note"] = "private owners' names and addresses blanked"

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
            "include_private_owners": include_private_owners,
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


def _parquet_is_current(path: Path) -> bool:
    try:
        return SCHEMA_MARKER_COLUMN in pq.read_schema(path).names
    except Exception:
        return False


def restore_ca_aircraft(data_root: Path = Path("data"), quiet: bool = False,
                        refresh_db: bool = False) -> Optional[Path]:
    """Rebuild publish/ca_aircraft.parquet from sources/ccarcs/ if it's missing or outdated.

    Outdated means written by an older hangarbay (before owner_type existed).
    The rebuild follows the saved include-private-owners choice (default: omit).
    Returns the rebuilt path, or None if nothing was done.
    """
    parquet = data_root / "publish" / f"{TABLE_NAME}.parquet"
    if parquet.exists() and _parquet_is_current(parquet):
        return None
    saved = data_root / SOURCE_RELDIR
    if not (saved / CURR_FILE).exists():
        return None
    if not quiet:
        reason = "outdated" if parquet.exists() else "missing"
        console.print(f"[cyan]Rebuilding {TABLE_NAME} ({reason}) from {SOURCE_RELDIR}...[/cyan]")
    return import_ccarcs(saved, data_root=data_root, quiet=quiet, refresh_db=refresh_db)
