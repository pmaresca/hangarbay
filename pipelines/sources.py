"""Optional data sources beyond the FAA registry, and how `hangar update` treats them.

A source is refreshed by `hangar update` / `hb.load_data()` only once it has
been set up locally (imported at least once, so a copy exists under
data/sources/). Sources that can't be downloaded automatically are left as they
are and reported by `hangar status`.

To add a source, write its is_set_up / refresh / status functions and append an
OptionalSource to SOURCES.
"""

import json
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from rich.console import Console

console = Console()

FAA = "faa"


@dataclass(frozen=True)
class RefreshResult:
    source: str
    outcome: str          # "updated" | "unchanged" | "failed" | "manual"
    message: str


@dataclass(frozen=True)
class SourceStatus:
    source: str
    label: str
    as_of: Optional[str]      # ISO date the local copy was downloaded/imported
    age_days: Optional[int]
    note: str = ""


@dataclass(frozen=True)
class OptionalSource:
    name: str
    label: str
    is_set_up: Callable[[Path], bool]
    status: Callable[[Path], SourceStatus]
    # Downloads and re-imports into publish/ (refresh_db=False: publish builds the database).
    # None for sources that can only be updated by hand.
    refresh: Optional[Callable[[Path, bool], RefreshResult]] = None


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _age(iso: Optional[str]) -> Optional[int]:
    if not iso:
        return None
    try:
        # Import times are stored in UTC, so compare with today's UTC date
        return (datetime.now(timezone.utc).date() - date.fromisoformat(iso[:10])).days
    except ValueError:
        return None


def _file_date(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).date().isoformat()


# ---- Canada (Transport Canada CCARCS) ----------------------------------------

def _ca_set_up(data_root: Path) -> bool:
    from pipelines.ccarcs import CURR_FILE, SOURCE_RELDIR
    return (data_root / SOURCE_RELDIR / CURR_FILE).exists()


def _ca_refresh(data_root: Path, quiet: bool) -> RefreshResult:
    from pipelines.ccarcs import (
        SOURCE_RELDIR, TABLE_NAME, download_ccarcs, dump_hashes, import_ccarcs, load_settings,
    )

    with tempfile.TemporaryDirectory(prefix="ccarcs-") as tmp:
        download_ccarcs(Path(tmp), quiet=quiet)
        previous = load_settings(data_root).get("source_sha256")
        parquet = data_root / "publish" / f"{TABLE_NAME}.parquet"
        if previous and dump_hashes(Path(tmp)) == previous and parquet.exists():
            return RefreshResult("ca", "unchanged", "Canadian register unchanged since the last import")
        import_ccarcs(Path(tmp), data_root=data_root, quiet=quiet, refresh_db=False)
    meta = _read_json(data_root / "publish" / "_meta" / f"{TABLE_NAME}.json")
    return RefreshResult("ca", "updated",
                         f"Canadian register updated ({meta.get('row_count', '?'):,} aircraft)"
                         if isinstance(meta.get("row_count"), int) else "Canadian register updated")


def _ca_status(data_root: Path) -> SourceStatus:
    from pipelines.ccarcs import CURR_FILE, SOURCE_RELDIR, TABLE_NAME, load_settings

    meta = _read_json(data_root / "publish" / "_meta" / f"{TABLE_NAME}.json")
    as_of = (meta.get("imported_at") or "")[:10] or _file_date(data_root / SOURCE_RELDIR / CURR_FILE)
    owners = ("private owners included" if load_settings(data_root).get("include_private_owners")
              else "private owners omitted")
    return SourceStatus("ca", "Canada (Transport Canada)", as_of, _age(as_of),
                        f"refreshed by 'hangar update'; {owners}")


# ---- FAA Aircraft Characteristics Database ---------------------------------------

def _acd_set_up(data_root: Path) -> bool:
    from pipelines.aircraft_types import latest_acd_source
    return latest_acd_source(data_root) is not None


def _acd_status(data_root: Path) -> SourceStatus:
    from pipelines.aircraft_types import ACD_SOURCE_PAGE, TABLE_NAME, latest_acd_source

    meta = _read_json(data_root / "publish" / "_meta" / f"{TABLE_NAME}.json")
    as_of = (meta.get("imported_at") or "")[:10] or _file_date(latest_acd_source(data_root))
    latest = meta.get("latest_row_update")
    note = f"newest entry {latest}; " if latest else ""
    return SourceStatus("acd", "Aircraft types (FAA ACD)", as_of, _age(as_of),
                        note + f"update by hand: download a new workbook from {ACD_SOURCE_PAGE} "
                               "and run 'hangar import-acd'")


SOURCES: list[OptionalSource] = [
    OptionalSource("ca", "Canada (Transport Canada)", _ca_set_up, _ca_status, _ca_refresh),
    OptionalSource("acd", "Aircraft types (FAA ACD)", _acd_set_up, _acd_status),
]
SOURCE_NAMES = [FAA] + [s.name for s in SOURCES]


def parse_only(only: Optional[str]) -> Optional[set[str]]:
    """`--only faa,ca` -> {"faa", "ca"}; None means everything that's set up."""
    if not only:
        return None
    names = {n.strip().lower() for n in only.split(",") if n.strip()}
    unknown = names - set(SOURCE_NAMES)
    if unknown:
        raise ValueError(f"Unknown source(s) {sorted(unknown)}; choose from {', '.join(SOURCE_NAMES)}")
    return names


def set_up_sources(data_root: Path) -> list[OptionalSource]:
    return [s for s in SOURCES if s.is_set_up(data_root)]


def refresh_optional_sources(data_root: Path, only: Optional[set[str]] = None,
                             quiet: bool = False) -> list[RefreshResult]:
    """Refresh every set-up optional source (or those in `only`).

    A failure is reported and the previous copy kept, so it never stops the FAA update.
    """
    say = (lambda msg: None) if quiet else console.print
    results = []
    for source in set_up_sources(data_root):
        if only is not None and source.name not in only:
            continue
        if source.refresh is None:
            status = source.status(data_root)
            results.append(RefreshResult(source.name, "manual",
                                         f"{source.label}: imported {status.as_of}; {status.note}"))
            continue
        try:
            results.append(source.refresh(data_root, quiet))
        except Exception as e:  # keep the previous copy; the FAA update goes on
            results.append(RefreshResult(source.name, "failed",
                                         f"{source.label}: refresh failed ({e}); keeping the previous copy"))
    styles = {"updated": "green", "unchanged": "green", "manual": "dim", "failed": "yellow"}
    for r in results:
        mark = "⚠" if r.outcome == "failed" else "✓" if r.outcome != "manual" else "·"
        say(f"[{styles[r.outcome]}]{mark} {r.message}[/{styles[r.outcome]}]")
    return results


def sources_status(data_root: Path) -> list[SourceStatus]:
    return [s.status(data_root) for s in set_up_sources(data_root)]
