"""Shared fleet query used by `hangar fleet` and `hb.fleet()`."""

import re
from typing import Iterable, Optional, Union

import duckdb

from hangarbay.type_info import has_table, type_info_sql

ICAO_CODE_LETTERS = ("A", "B", "C", "D", "E", "F")

FilterValues = Optional[Union[str, Iterable[str]]]


def _split(values: FilterValues) -> list[str]:
    """Accept "C", "C,D", "C|D" or ["C", "D"]; return stripped, uppercased, de-duplicated values."""
    if values is None:
        return []
    if isinstance(values, str):
        values = re.split(r"[,|]", values)
    out = []
    for v in values:
        v = str(v).strip().upper()
        if v and v not in out:
            out.append(v)
    return out


def parse_sizes(size: FilterValues) -> list[str]:
    """Parse ICAO code letters; ranges like "C-E" are expanded."""
    letters = []
    for part in _split(size):
        m = re.fullmatch(r"([A-F])\s*-\s*([A-F])", part)
        if m:
            lo, hi = sorted(m.groups())
            expanded = [c for c in ICAO_CODE_LETTERS if lo <= c <= hi]
        elif part in ICAO_CODE_LETTERS:
            expanded = [part]
        else:
            raise ValueError(
                f"Invalid ICAO size {part!r}: use code letters A-F, e.g. 'C', 'C,D' or 'C-E'"
            )
        letters += [c for c in expanded if c not in letters]
    return letters


def build_fleet_query(
    conn: duckdb.DuckDBPyConnection,
    owner: str,
    state: Optional[str] = None,
    size: FilterValues = None,
    iata: FilterValues = None,
    limit: int = 0,
) -> tuple[str, list]:
    """Build the fleet SQL and its parameters.

    Args:
        owner: Owner name substring, case-insensitive; | separates alternatives
        state: Owner state (e.g. "CA")
        size: ICAO aerodrome reference code letter(s): "C", "C,D", "C-E" or a list.
            Needs the aircraft_types table (`hangar import-acd`).
        iata: IATA aircraft type code(s): "32B", "32B,7M8" or a list. Matches aircraft
            whose ICAO type is any type the code covers (group codes like 32S cover several).
        limit: Maximum rows (0 for all)

    Aircraft whose make/model isn't mapped to an ICAO type never match size or iata filters.

    Raises:
        ValueError: bad size letter, unknown IATA code, or a filter whose tables are missing.
    """
    sizes = parse_sizes(size)
    iata_codes = _split(iata)

    info = type_info_sql(conn)
    has_mapping, has_types = info.has_mapping, info.has_types

    if (sizes or iata_codes) and not has_mapping:
        raise ValueError(
            "This database has no make_model_icao table; run 'hangar publish' to rebuild it."
        )
    if sizes and not has_types:
        raise ValueError(
            "Filtering by size needs the aircraft_types table; import the FAA Aircraft "
            "Characteristics Database with 'hangar import-acd <workbook.xlsx>'."
        )
    if iata_codes:
        if not has_table(conn, "iata_aircraft_types"):
            raise ValueError(
                "This database has no iata_aircraft_types table; run 'hangar publish' to rebuild it."
            )
        placeholders = ", ".join("?" * len(iata_codes))
        known = {
            r[0] for r in conn.execute(
                f"SELECT DISTINCT iata_code FROM iata_aircraft_types WHERE iata_code IN ({placeholders})",
                iata_codes,
            ).fetchall()
        }
        unknown = [c for c in iata_codes if c not in known]
        if unknown:
            raise ValueError(
                f"Unknown IATA aircraft type code(s): {', '.join(unknown)}. "
                "Add them to data/sources/iata_icao_overrides.csv and run 'hangar map-types'."
            )

    columns = [
        "a.n_number", "a.maker", "a.model", "a.year_mfr", "a.reg_status",
        "o.owner_name", "o.city", "o.state",
    ]
    joins = ["JOIN owners_clean o ON a.n_number = o.n_number"] + info.joins
    if has_mapping:
        columns.append("x.icao_code")
    if has_types:
        columns += ["t.icao_code_letter", "t.adg"]

    params: list = []
    owner_terms = [term.strip() for term in owner.split("|")]
    where = ["(" + " OR ".join("LOWER(o.owner_name) LIKE LOWER(?)" for _ in owner_terms) + ")"]
    params += [f"%{term}%" for term in owner_terms]

    if state:
        where.append("UPPER(o.state) = UPPER(?)")
        params.append(state)
    if sizes:
        where.append(f"t.icao_code_letter IN ({', '.join('?' * len(sizes))})")
        params += sizes
    if iata_codes:
        where.append(
            "x.icao_code IN (SELECT icao_code FROM iata_aircraft_types "
            f"WHERE iata_code IN ({', '.join('?' * len(iata_codes))}))"
        )
        params += iata_codes

    sql = (
        f"SELECT {', '.join(columns)}\n"
        f"FROM aircraft_decoded a\n"
        + "\n".join(joins)
        + "\nWHERE " + "\n  AND ".join(where)
        + "\nORDER BY a.n_number"
    )
    if limit and limit > 0:
        sql += f"\nLIMIT {int(limit)}"
    return sql, params
