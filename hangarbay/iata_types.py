"""IATA aircraft type codes (SSIM Appendix A) -> ICAO type designators.

Schedules and airline ops data use IATA equipment codes (``32B``, ``7M8``,
``E7W``). Many are specific to one ICAO type, but group codes such as ``32S``
(A318/A319/A320/A321) or ``CRJ`` cover several, so the mapping is
many-to-many: one row per (iata_code, icao_code).

The bundled seed is ``hangarbay/data/iata_icao_types.csv``. Local additions or
corrections go in ``<data_root>/sources/iata_icao_overrides.csv`` (same
columns; ``source`` optional). Override rows replace *all* seed rows for the
same IATA code, so an override can narrow a group as well as add one.
"""

from __future__ import annotations

import csv
import re
from importlib import resources
from pathlib import Path

COLUMNS = ["iata_code", "icao_code", "iata_name", "source"]
IATA_CODE_RE = re.compile(r"^[A-Z0-9]{3}$")
ICAO_DESIGNATOR_RE = re.compile(r"^[A-Z][A-Z0-9]{1,3}$")


def _parse(text: str, label: str, default_source: str) -> list[dict]:
    reader = csv.DictReader(line for line in text.splitlines() if not line.startswith("#"))
    missing = [c for c in ("iata_code", "icao_code") if c not in (reader.fieldnames or [])]
    if missing:
        raise ValueError(f"{label} is missing columns: {missing}")

    rows, seen = [], set()
    for line_no, row in enumerate(reader, start=2):
        iata = (row.get("iata_code") or "").strip().upper()
        icao = (row.get("icao_code") or "").strip().upper()
        if not iata and not icao:
            continue
        if not IATA_CODE_RE.match(iata):
            raise ValueError(f"{label}:{line_no}: invalid IATA code {iata!r}")
        if not ICAO_DESIGNATOR_RE.match(icao):
            raise ValueError(f"{label}:{line_no}: invalid ICAO designator {icao!r}")
        if (iata, icao) in seen:
            raise ValueError(f"{label}:{line_no}: duplicate entry {iata} -> {icao}")
        seen.add((iata, icao))
        rows.append({
            "iata_code": iata,
            "icao_code": icao,
            "iata_name": (row.get("iata_name") or "").strip() or None,
            "source": (row.get("source") or "").strip() or default_source,
        })
    return rows


def read_iata_types(path: str | Path | None = None, default_source: str = "seed") -> list[dict]:
    """Read an IATA->ICAO CSV. Defaults to the bundled seed file.

    Raises:
        ValueError: on malformed codes, missing columns or duplicate pairs.
    """
    if path is None:
        text = resources.files("hangarbay.data").joinpath("iata_icao_types.csv").read_text("utf-8")
        return _parse(text, "iata_icao_types.csv", default_source)
    path = Path(path).expanduser()
    return _parse(path.read_text("utf-8"), path.name, default_source)


def load_iata_types(overrides_path: str | Path | None = None) -> list[dict]:
    """Seed rows with any overrides applied (override codes replace seed codes wholesale)."""
    rows = read_iata_types()
    if overrides_path is None or not Path(overrides_path).expanduser().exists():
        return rows
    overrides = read_iata_types(overrides_path, default_source="override")
    replaced = {r["iata_code"] for r in overrides}
    return [r for r in rows if r["iata_code"] not in replaced] + overrides


def iata_to_icao(iata_code: str, rows: list[dict] | None = None) -> list[str]:
    """Return the ICAO designators an IATA code covers (empty if unknown)."""
    code = (iata_code or "").strip().upper()
    rows = read_iata_types() if rows is None else rows
    return sorted(r["icao_code"] for r in rows if r["iata_code"] == code)
