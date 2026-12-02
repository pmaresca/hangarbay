"""Shared fleet query used by `hangar fleet` and `hb.fleet()`."""

import re
from typing import Iterable, Optional, Union

import duckdb

from hangarbay.type_info import has_table, province_code_sql, type_info_sql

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


REGISTRIES = ("all", "us", "ca")


def build_fleet_query(
    conn: duckdb.DuckDBPyConnection,
    owner: str,
    state: Optional[str] = None,
    size: FilterValues = None,
    iata: FilterValues = None,
    limit: int = 0,
    registry: str = "all",
) -> tuple[str, list]:
    """Build the fleet SQL and its parameters.

    Args:
        owner: Owner name substring, case-insensitive; | separates alternatives
        state: Owner state or province (e.g. "CA", "ON" or "Ontario")
        size: ICAO aerodrome reference code letter(s): "C", "C,D", "C-E" or a list.
            Needs the aircraft_types table (`hangar import-acd`).
        iata: IATA aircraft type code(s): "32B", "32B,7M8" or a list. Matches aircraft
            whose ICAO type is any type the code covers (group codes like 32S cover several).
        limit: Maximum rows (0 for all)
        registry: "us" (FAA), "ca" (Transport Canada, needs `hangar import-ccarcs`) or
            "all" (both, when the Canadian register has been imported)

    Results have registry ("FAA"/"TC") and registration ("N102DN", "C-FXCA") columns;
    n_number is the FAA N-number without the N (empty for Canadian rows). Canadian rows
    are currently registered aircraft; private owners only match if the register was
    imported with --include-private-owners. Aircraft whose make/model isn't mapped to an ICAO type never match
    size or iata filters.

    Raises:
        ValueError: bad size letter, unknown IATA code, unknown registry, or a filter
            whose tables are missing.
    """
    registry = (registry or "all").lower()
    if registry not in REGISTRIES:
        raise ValueError(f"Unknown registry {registry!r}: use 'us', 'ca' or 'all'")
    sizes = parse_sizes(size)
    iata_codes = _split(iata)

    has_ca = has_table(conn, "ca_aircraft")
    if registry == "ca" and not has_ca:
        raise ValueError("The Canadian register isn't imported; run 'hangar import-ccarcs'.")
    sides = (["us"] if registry in ("us", "all") else []) + (["ca"] if registry in ("ca", "all") and has_ca else [])
    infos = {side: type_info_sql(conn, registry=side) for side in sides}

    for side, info in infos.items():
        if (sizes or iata_codes) and not info.has_mapping:
            table = "ca_make_model_icao" if side == "ca" else "make_model_icao"
            raise ValueError(f"This database has no {table} table; run 'hangar publish' to rebuild it.")
    if sizes and not any(i.has_types for i in infos.values()):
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

    # Type columns appear when any included registry can provide them
    with_type = any(i.has_mapping for i in infos.values())
    with_size = any(i.has_types for i in infos.values())
    owner_terms = [term.strip() for term in owner.split("|")]

    selects, params = [], []
    for side, info in infos.items():
        if side == "us":
            cols = ["'FAA' AS registry", "'N' || a.n_number AS registration", "a.n_number",
                    "a.maker", "a.model", "a.year_mfr", "a.reg_status",
                    "o.owner_name", "o.city", "o.state"]
            source = "aircraft_decoded a\nJOIN owners_clean o ON a.n_number = o.n_number"
            name_match = "LOWER(o.owner_name) LIKE LOWER(?)"
            where, side_params = [], []
            if state:
                where.append("UPPER(o.state) = UPPER(?)")
                side_params.append(state)
        else:
            cols = ["'TC' AS registry", "a.registration", "NULL::VARCHAR AS n_number",
                    "a.make AS maker", "a.model", "a.year_mfr", "a.status AS reg_status",
                    "a.owner_name", "a.owner_city AS city",
                    f"{province_code_sql('a.owner_province')} AS state"]
            source = "ca_aircraft a"
            name_match = ("(LOWER(a.owner_name) LIKE LOWER(?) "
                          "OR LOWER(a.owner_trade_name) LIKE LOWER(?))")
            where, side_params = ["a.is_registered"], []
            if state:
                where.append(f"(UPPER({province_code_sql('a.owner_province')}) = UPPER(?) "
                             "OR UPPER(a.owner_province) = UPPER(?))")
                side_params += [state, state]

        if with_type:
            cols.append("x.icao_code" if info.has_mapping else "NULL::VARCHAR AS icao_code")
        if with_size:
            cols += (["t.icao_code_letter", "t.adg"] if info.has_types
                     else ["NULL::VARCHAR AS icao_code_letter", "NULL::VARCHAR AS adg"])

        owner_sql = "(" + " OR ".join(name_match for _ in owner_terms) + ")"
        owner_params = [f"%{t}%" for t in owner_terms for _ in range(name_match.count("?"))]
        where = [owner_sql] + where
        side_params = owner_params + side_params
        if sizes:
            where.append(f"t.icao_code_letter IN ({', '.join('?' * len(sizes))})")
            side_params += sizes
        if iata_codes:
            where.append(
                "x.icao_code IN (SELECT icao_code FROM iata_aircraft_types "
                f"WHERE iata_code IN ({', '.join('?' * len(iata_codes))}))"
            )
            side_params += iata_codes

        # Joins skip the IATA subquery (alias ia); fleet only needs x and t
        joins = [j for j in info.joins if " ia ON " not in j]
        selects.append(
            f"SELECT {', '.join(cols)}\nFROM {source}\n" + "\n".join(joins)
            + "\nWHERE " + "\n  AND ".join(where)
        )
        params += side_params

    sql = ("SELECT * FROM (\n" + "\nUNION ALL\n".join(selects)
           + "\n) fleet\nORDER BY registry, registration")
    if limit and limit > 0:
        sql += f"\nLIMIT {int(limit)}"
    return sql, params
