"""SQL pieces that attach ICAO type, IATA codes and size to registry aircraft.

Used by search and fleet. Each piece is only included when the database has the
tables it needs: make_model_icao and iata_aircraft_types are built on every
publish, aircraft_types only after `hangar import-acd`.
"""

import re
from dataclasses import dataclass, field

import duckdb

# Size columns pulled from aircraft_types for search output
SIZE_COLUMNS = [
    "icao_code_letter", "adg", "tdg", "icao_wtc",
    "wingspan_ft", "wingspan_m", "length_ft", "tail_height_ft", "mtow_lb",
]

# One row per ICAO type: IATA codes that mean only that type, and group codes
# that also cover other types (32S = A318/A319/A320/A321)
IATA_BY_ICAO_SQL = """
    SELECT g.icao_code,
           string_agg(g.iata_code, ',' ORDER BY g.iata_code) FILTER (WHERE g.n_types = 1) AS iata_codes,
           string_agg(g.iata_code, ',' ORDER BY g.iata_code) FILTER (WHERE g.n_types > 1) AS iata_group_codes
    FROM (
        SELECT iata_code, icao_code, COUNT(*) OVER (PARTITION BY iata_code) AS n_types
        FROM iata_aircraft_types
    ) g
    GROUP BY g.icao_code
"""


def has_table(conn: duckdb.DuckDBPyConnection, name: str) -> bool:
    return conn.execute(
        "SELECT COUNT(*) FROM duckdb_tables() WHERE table_name = ?", [name]
    ).fetchone()[0] > 0


@dataclass
class TypeInfoSQL:
    """Joins (aliases x, t, ia) and flags for what this database can provide."""
    has_mapping: bool = False
    has_types: bool = False
    has_iata: bool = False
    joins: list[str] = field(default_factory=list)


def type_info_sql(conn: duckdb.DuckDBPyConnection, aircraft_alias: str = "a",
                  registry: str = "us") -> TypeInfoSQL:
    """Build LEFT JOINs from an aircraft row to its type info.

    registry="us": the row is from aircraft / aircraft_decoded (joined by mfr_mdl_code).
    registry="ca": the row is from ca_aircraft (joined by make, manufacturer and model).

    Aliases: x = the make/model -> ICAO mapping, t = aircraft_types,
    ia = IATA codes per ICAO type.
    """
    info = TypeInfoSQL()
    a = aircraft_alias
    if registry == "ca":
        info.has_mapping = has_table(conn, "ca_make_model_icao")
        join = (f"LEFT JOIN ca_make_model_icao x ON x.make IS NOT DISTINCT FROM {a}.make"
                f" AND x.manufacturer IS NOT DISTINCT FROM {a}.manufacturer"
                f" AND x.model IS NOT DISTINCT FROM {a}.model")
    else:
        info.has_mapping = has_table(conn, "make_model_icao")
        join = f"LEFT JOIN make_model_icao x ON x.mfr_mdl_code = {a}.mfr_mdl_code"
    if not info.has_mapping:
        return info
    info.joins.append(join)
    info.has_types = has_table(conn, "aircraft_types")
    if info.has_types:
        info.joins.append("LEFT JOIN aircraft_types t ON t.icao_code = x.icao_code")
    info.has_iata = has_table(conn, "iata_aircraft_types")
    if info.has_iata:
        info.joins.append(f"LEFT JOIN ({IATA_BY_ICAO_SQL}) ia ON ia.icao_code = x.icao_code")
    return info


def search_type_columns(info: TypeInfoSQL) -> list[str]:
    """Columns search returns: ICAO type, match source, IATA codes, size."""
    cols = []
    if info.has_mapping:
        cols += ["x.icao_code", "x.match_source AS icao_match_source"]
    if info.has_iata:
        cols += ["ia.iata_codes", "ia.iata_group_codes"]
    if info.has_types:
        cols += [f"t.{c}" for c in SIZE_COLUMNS]
    return cols


# ---- Canadian registrations -------------------------------------------------

# C-FABC / C-GABC / C-IABC, also written CGABC, or old-style CF-ABC
_CA_MARK_RE = re.compile(r"C-?([FGI][A-Z]{3})")

# Owner provinces are stored in full; accept the postal abbreviations too
CA_PROVINCES = {
    "AB": "Alberta", "BC": "British Columbia", "MB": "Manitoba", "NB": "New Brunswick",
    "NL": "Newfoundland and Labrador", "NS": "Nova Scotia", "NT": "Northwest Territories",
    "NU": "Nunavut", "ON": "Ontario", "PE": "Prince Edward Island", "QC": "Quebec",
    "SK": "Saskatchewan", "YT": "Yukon",
}


def canadian_mark(registration: str | None) -> str | None:
    """Return the 4-letter Canadian mark ("GTAT") for C-GTAT / CGTAT / CF-ABC style input."""
    if not registration:
        return None
    text = re.sub(r"[\s-]", "", registration.strip().upper())
    m = _CA_MARK_RE.fullmatch(text)
    return m.group(1) if m else None


def province_code_sql(column: str) -> str:
    """SQL CASE turning a full province name into its 2-letter code (else the name)."""
    whens = " ".join(f"WHEN '{name}' THEN '{code}'" for code, name in CA_PROVINCES.items())
    return f"CASE {column} {whens} ELSE {column} END"


def ca_search_sql(conn: duckdb.DuckDBPyConnection) -> tuple[str, TypeInfoSQL]:
    """SQL (one parameter: the mark) for a Canadian aircraft with its type, IATA codes and size."""
    info = type_info_sql(conn, registry="ca")
    cols = ["a.*"] + search_type_columns(info)
    sql = (f"SELECT {', '.join(cols)}\nFROM ca_aircraft a\n" + "\n".join(info.joins)
           + "\nWHERE a.mark = ?")
    return sql, info
