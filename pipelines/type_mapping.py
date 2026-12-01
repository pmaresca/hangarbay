"""Build the make_model_icao table and aircraft_sized view in registry.duckdb.

make_model_icao maps each registry mfr_mdl_code to an ICAO type designator (see
hangarbay/type_mapping.py). aircraft_sized joins registry aircraft through that
mapping to aircraft_types, and exists only once `hangar import-acd` has been run.

Both are rebuilt on every `hangar publish`; `hangar map-types` rebuilds them in
an existing database (e.g. after editing sources/icao_type_overrides.csv).
"""

from pathlib import Path

import duckdb
import pandas as pd
from rich.console import Console

from hangarbay.type_mapping import TypeMapper

console = Console()

MAPPING_TABLE = "make_model_icao"
SIZED_VIEW = "aircraft_sized"
OVERRIDES_RELPATH = Path("sources") / "icao_type_overrides.csv"


def _has_table(conn: duckdb.DuckDBPyConnection, name: str) -> bool:
    return bool(conn.execute(
        "SELECT COUNT(*) FROM duckdb_tables() WHERE table_name = ?", [name]
    ).fetchone()[0])


def build_mapping_frame(make_model: pd.DataFrame, mapper: TypeMapper) -> pd.DataFrame:
    """Map an aircraft_make_model frame (mfr_mdl_code, maker, model) to ICAO codes.

    Only rows that resolve are returned.
    """
    cache: dict[tuple, object] = {}
    rows = []
    for code, maker, model in make_model[["mfr_mdl_code", "maker", "model"]].itertuples(index=False):
        key = (maker, model)
        if key not in cache:
            cache[key] = mapper.match(maker, model)
        match = cache[key]
        if match is not None:
            rows.append((code, match.icao_code, match.source, match.rule))
    return pd.DataFrame(rows, columns=["mfr_mdl_code", "icao_code", "match_source", "match_rule"])


def create_aircraft_sized_view(conn: duckdb.DuckDBPyConnection) -> bool:
    """Create aircraft_sized if both make_model_icao and aircraft_types exist."""
    if not (_has_table(conn, MAPPING_TABLE) and _has_table(conn, "aircraft_types")):
        return False
    conn.execute(f"""
        CREATE OR REPLACE VIEW {SIZED_VIEW} AS
        SELECT
            a.n_number,
            a.mode_s_code_hex,
            a.year_mfr,
            a.is_deregistered,
            m.maker,
            m.model,
            x.icao_code,
            x.match_source,
            x.match_rule,
            t.icao_code_letter,
            t.adg,
            t.tdg,
            t.aac,
            t.icao_wtc,
            t.wingspan_ft,
            t.wingspan_m,
            t.length_ft,
            t.tail_height_ft,
            t.mtow_lb
        FROM aircraft a
        LEFT JOIN aircraft_make_model m ON m.mfr_mdl_code = a.mfr_mdl_code
        LEFT JOIN {MAPPING_TABLE} x ON x.mfr_mdl_code = a.mfr_mdl_code
        LEFT JOIN aircraft_types t ON t.icao_code = x.icao_code
    """)
    return True


def build_type_mapping(conn: duckdb.DuckDBPyConnection, data_root: Path,
                       quiet: bool = False) -> int:
    """(Re)create make_model_icao (and aircraft_sized when possible). Returns mapped row count."""
    say = (lambda msg: None) if quiet else console.print
    overrides = data_root / OVERRIDES_RELPATH
    mapper = TypeMapper(overrides_path=overrides)
    if overrides.exists():
        say(f"[dim]Using ICAO type overrides from {overrides}[/dim]")

    make_model = conn.execute(
        "SELECT mfr_mdl_code, maker, model FROM aircraft_make_model"
    ).fetchdf()
    mapping = build_mapping_frame(make_model, mapper)

    conn.register("_mapping_df", mapping)
    try:
        conn.execute(f"CREATE OR REPLACE TABLE {MAPPING_TABLE} AS SELECT * FROM _mapping_df")
    finally:
        conn.unregister("_mapping_df")
    conn.execute(
        f"CREATE INDEX IF NOT EXISTS idx_{MAPPING_TABLE}_mfr_mdl_code ON {MAPPING_TABLE}(mfr_mdl_code)"
    )
    say(f"[green]✓ Mapped {len(mapping):,} of {len(make_model):,} make/model codes to ICAO types[/green]")

    if create_aircraft_sized_view(conn):
        say(f"[green]✓ Created {SIZED_VIEW} view[/green]")
    else:
        say(f"[dim]{SIZED_VIEW} view needs aircraft_types; run 'hangar import-acd' to add it[/dim]")
    return len(mapping)


def coverage_summary(conn: duckdb.DuckDBPyConnection, limit: int = 15) -> dict:
    """Registry coverage of the mapping, overall and for unmapped turbine types."""
    totals = conn.execute(f"""
        SELECT
            COUNT(*) AS aircraft,
            COUNT(x.icao_code) AS mapped,
            COUNT(*) FILTER (WHERE m.engine_type IN ('2', '4', '5')) AS turbine,
            COUNT(x.icao_code) FILTER (WHERE m.engine_type IN ('2', '4', '5')) AS turbine_mapped
        FROM aircraft a
        LEFT JOIN aircraft_make_model m USING (mfr_mdl_code)
        LEFT JOIN {MAPPING_TABLE} x USING (mfr_mdl_code)
    """).fetchone()
    unmapped = conn.execute(f"""
        SELECT m.maker, m.model, COUNT(*) AS n
        FROM aircraft a
        JOIN aircraft_make_model m USING (mfr_mdl_code)
        LEFT JOIN {MAPPING_TABLE} x USING (mfr_mdl_code)
        WHERE x.icao_code IS NULL AND m.engine_type IN ('2', '4', '5')
        GROUP BY ALL ORDER BY n DESC LIMIT ?
    """, [limit]).fetchall()
    return {
        "aircraft": totals[0], "mapped": totals[1],
        "turbine": totals[2], "turbine_mapped": totals[3],
        "top_unmapped_turbine": unmapped,
    }


def map_types(data_root: Path = Path("data"), quiet: bool = False) -> dict:
    """Rebuild the mapping in an existing registry.duckdb and return coverage stats."""
    duckdb_path = data_root / "publish" / "registry.duckdb"
    if not duckdb_path.exists():
        raise FileNotFoundError(f"{duckdb_path} not found; run 'hangar update' first")
    conn = duckdb.connect(str(duckdb_path))
    try:
        build_type_mapping(conn, data_root, quiet=quiet)
        return coverage_summary(conn)
    finally:
        conn.close()
