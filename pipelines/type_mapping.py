"""Build the type-mapping tables and size views in registry.duckdb.

- make_model_icao: registry mfr_mdl_code -> ICAO type designator (hangarbay/type_mapping.py)
- iata_aircraft_types: IATA equipment code -> ICAO designator(s) (hangarbay/iata_types.py)
- aircraft_sized: registry aircraft joined through make_model_icao to aircraft_types
- iata_type_sizes: one row per IATA code with the size range of the types it covers
- ca_make_model_icao / ca_aircraft_sized: the same for the Canadian register
  (only once `hangar import-ccarcs` has been run)

The size views exist only once `hangar import-acd` has been run.

Both are rebuilt on every `hangar publish`; `hangar map-types` rebuilds them in
an existing database (e.g. after editing sources/icao_type_overrides.csv).
"""

from pathlib import Path

import duckdb
import pandas as pd
from rich.console import Console

from hangarbay.iata_types import load_iata_types
from hangarbay.type_mapping import TypeMapper

console = Console()

MAPPING_TABLE = "make_model_icao"
SIZED_VIEW = "aircraft_sized"
IATA_TABLE = "iata_aircraft_types"
IATA_SIZES_VIEW = "iata_type_sizes"
OVERRIDES_RELPATH = Path("sources") / "icao_type_overrides.csv"
IATA_OVERRIDES_RELPATH = Path("sources") / "iata_icao_overrides.csv"
CA_TABLE = "ca_aircraft"
CA_MAPPING_TABLE = "ca_make_model_icao"
CA_SIZED_VIEW = "ca_aircraft_sized"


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


def create_iata_sizes_view(conn: duckdb.DuckDBPyConnection) -> bool:
    """Create iata_type_sizes if both iata_aircraft_types and aircraft_types exist.

    icao_code_letter / adg are set only when every type the IATA code covers is
    in aircraft_types and they all agree; otherwise use the _min/_max columns.
    ADG is roman numerals, which sort correctly as text (I < II < ... < VI).
    """
    if not (_has_table(conn, IATA_TABLE) and _has_table(conn, "aircraft_types")):
        return False
    conn.execute(f"""
        CREATE OR REPLACE VIEW {IATA_SIZES_VIEW} AS
        SELECT
            i.iata_code,
            any_value(i.iata_name) AS iata_name,
            COUNT(*) AS n_icao_types,
            string_agg(i.icao_code, ',' ORDER BY i.icao_code) AS icao_codes,
            COUNT(t.icao_code) AS n_icao_types_in_acd,
            CASE WHEN COUNT(t.icao_code) = COUNT(*)
                  AND COUNT(DISTINCT t.icao_code_letter) = 1
                 THEN MIN(t.icao_code_letter) END AS icao_code_letter,
            MIN(t.icao_code_letter) AS icao_code_letter_min,
            MAX(t.icao_code_letter) AS icao_code_letter_max,
            CASE WHEN COUNT(t.icao_code) = COUNT(*) AND COUNT(DISTINCT t.adg) = 1
                 THEN MIN(t.adg) END AS adg,
            MIN(t.adg) AS adg_min,
            MAX(t.adg) AS adg_max,
            MIN(t.wingspan_m) AS wingspan_m_min,
            MAX(t.wingspan_m) AS wingspan_m_max
        FROM {IATA_TABLE} i
        LEFT JOIN aircraft_types t ON t.icao_code = i.icao_code
        GROUP BY i.iata_code
    """)
    return True


def create_ca_sized_view(conn: duckdb.DuckDBPyConnection) -> bool:
    """Create ca_aircraft_sized if ca_aircraft, its mapping and aircraft_types exist."""
    if not all(_has_table(conn, t) for t in (CA_TABLE, CA_MAPPING_TABLE, "aircraft_types")):
        return False
    conn.execute(f"""
        CREATE OR REPLACE VIEW {CA_SIZED_VIEW} AS
        SELECT
            a.mark, a.registration, a.is_registered, a.status, a.mode_s_code_hex, a.year_mfr,
            a.make, a.manufacturer, a.model, a.category, a.weight_kg, a.owner_type, a.owner_name,
            x.icao_code, x.match_source, x.match_rule,
            t.icao_code_letter, t.adg, t.tdg, t.aac, t.icao_wtc,
            t.wingspan_ft, t.wingspan_m, t.length_ft, t.tail_height_ft, t.mtow_lb
        FROM {CA_TABLE} a
        LEFT JOIN {CA_MAPPING_TABLE} x
          ON x.make IS NOT DISTINCT FROM a.make
         AND x.manufacturer IS NOT DISTINCT FROM a.manufacturer
         AND x.model IS NOT DISTINCT FROM a.model
        LEFT JOIN aircraft_types t ON t.icao_code = x.icao_code
    """)
    return True


def create_size_views(conn: duckdb.DuckDBPyConnection) -> list[str]:
    """Create whichever size views the database has the tables for. Returns their names."""
    created = []
    if create_aircraft_sized_view(conn):
        created.append(SIZED_VIEW)
    if create_iata_sizes_view(conn):
        created.append(IATA_SIZES_VIEW)
    if create_ca_sized_view(conn):
        created.append(CA_SIZED_VIEW)
    return created


def build_ca_mapping(conn: duckdb.DuckDBPyConnection, data_root: Path,
                     quiet: bool = False, mapper: TypeMapper | None = None) -> int:
    """(Re)create ca_make_model_icao for the Canadian register. Returns mapped combinations.

    Tries the common name ("Cessna") first, then the ID-plate manufacturer, since
    either can carry the maker group (e.g. "Dehavilland" vs "Boeing of Canada").
    No-op when ca_aircraft hasn't been imported.
    """
    if not _has_table(conn, CA_TABLE):
        return 0
    say = (lambda msg: None) if quiet else console.print
    mapper = mapper or TypeMapper(overrides_path=data_root / OVERRIDES_RELPATH)
    combos = conn.execute(
        f"SELECT DISTINCT make, manufacturer, model FROM {CA_TABLE}"
    ).fetchall()
    rows = []
    for make, manufacturer, model in combos:
        match = mapper.match(make, model) or mapper.match(manufacturer, model)
        if match is not None:
            rows.append((make, manufacturer, model, match.icao_code, match.source, match.rule))
    frame = pd.DataFrame(rows, columns=["make", "manufacturer", "model",
                                        "icao_code", "match_source", "match_rule"])
    conn.register("_ca_mapping_df", frame)
    try:
        conn.execute(f"CREATE OR REPLACE TABLE {CA_MAPPING_TABLE} AS SELECT * FROM _ca_mapping_df")
    finally:
        conn.unregister("_ca_mapping_df")
    say(f"[green]✓ Mapped {len(frame):,} of {len(combos):,} Canadian make/model combinations[/green]")
    return len(frame)


def build_iata_table(conn: duckdb.DuckDBPyConnection, data_root: Path, quiet: bool = False) -> int:
    """(Re)create iata_aircraft_types from the seed CSV plus overrides. Returns row count."""
    say = (lambda msg: None) if quiet else console.print
    overrides = data_root / IATA_OVERRIDES_RELPATH
    if overrides.exists():
        say(f"[dim]Using IATA type overrides from {overrides}[/dim]")
    frame = pd.DataFrame(load_iata_types(overrides), columns=["iata_code", "icao_code", "iata_name", "source"])
    conn.register("_iata_df", frame)
    try:
        conn.execute(f"CREATE OR REPLACE TABLE {IATA_TABLE} AS SELECT * FROM _iata_df")
    finally:
        conn.unregister("_iata_df")
    say(f"[green]✓ Loaded {frame['iata_code'].nunique():,} IATA type codes "
        f"({len(frame):,} IATA->ICAO pairs)[/green]")
    return len(frame)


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

    build_iata_table(conn, data_root, quiet=quiet)
    build_ca_mapping(conn, data_root, quiet=quiet, mapper=mapper)

    views = create_size_views(conn)
    if views:
        say(f"[green]✓ Created {', '.join(views)} views[/green]")
    else:
        say(f"[dim]{SIZED_VIEW} and {IATA_SIZES_VIEW} views need aircraft_types; "
            f"run 'hangar import-acd' to add them[/dim]")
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

    # Rebuild ca_aircraft if it was imported by an older version (imported here:
    # pipelines.ccarcs imports this module)
    from pipelines.ccarcs import restore_ca_aircraft
    restore_ca_aircraft(data_root, quiet=quiet, refresh_db=True)

    conn = duckdb.connect(str(duckdb_path))
    try:
        build_type_mapping(conn, data_root, quiet=quiet)
        return coverage_summary(conn)
    finally:
        conn.close()
