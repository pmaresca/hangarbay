"""SQL pieces that attach ICAO type, IATA codes and size to registry aircraft.

Used by search and fleet. Each piece is only included when the database has the
tables it needs: make_model_icao and iata_aircraft_types are built on every
publish, aircraft_types only after `hangar import-acd`.
"""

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


def type_info_sql(conn: duckdb.DuckDBPyConnection, aircraft_alias: str = "a") -> TypeInfoSQL:
    """Build LEFT JOINs from an aircraft row (needs mfr_mdl_code) to its type info.

    Aliases: x = make_model_icao, t = aircraft_types, ia = IATA codes per ICAO type.
    """
    info = TypeInfoSQL()
    info.has_mapping = has_table(conn, "make_model_icao")
    if not info.has_mapping:
        return info
    info.joins.append(
        f"LEFT JOIN make_model_icao x ON x.mfr_mdl_code = {aircraft_alias}.mfr_mdl_code"
    )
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
