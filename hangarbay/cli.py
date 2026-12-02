"""CLI interface for hangarbay (command: hangar)."""

import json
from datetime import datetime
from pathlib import Path
from typing import Optional
import pandas as pd
import typer
from rich.console import Console

app = typer.Typer(
    name="hangar",
    help="FAA aircraft registry workflow tool",
    add_completion=False,
)
console = Console()


def get_data_age_info(data_root: Path = Path("data")) -> Optional[dict]:
    """
    Get information about the current data age.
    
    Returns:
        dict with 'snapshot_date', 'days_old', 'age_warning' or None if no data
    """
    manifest_path = data_root / "publish" / "_meta" / "normalize.json"
    
    if not manifest_path.exists():
        return None
    
    try:
        with open(manifest_path) as f:
            meta = json.load(f)
        
        snapshot_date_str = meta.get("snapshot_date", "unknown")
        if snapshot_date_str == "unknown":
            return None
        
        snapshot_date = datetime.fromisoformat(snapshot_date_str)
        days_old = (datetime.now() - snapshot_date).days
        
        return {
            "snapshot_date": snapshot_date_str,
            "days_old": days_old,
            "age_warning": days_old >= 30
        }
    except Exception:
        return None


def show_age_warning(skip_check: bool = False):
    """Show warning if data is stale (30+ days old)."""
    if skip_check:
        return
    
    age_info = get_data_age_info()
    if age_info and age_info["age_warning"]:
        console.print(
            f"[yellow]⚠️  Data is {age_info['days_old']} days old "
            f"(last updated: {age_info['snapshot_date']})[/yellow]"
        )
        console.print(f"[yellow]   Run 'hangar update' to fetch the latest FAA data[/yellow]\n")


@app.command()
def fetch(
    data_root: Path = typer.Option(Path("data"), help="Root data directory"),
    snapshot_date: Optional[str] = typer.Option(None, help="Snapshot date (YYYY-MM-DD)"),
):
    """Download latest FAA registry files and create manifest."""
    from pipelines.fetch import fetch as fetch_pipeline
    
    try:
        raw_dir = fetch_pipeline(data_root=data_root, snapshot_date=snapshot_date)
        console.print(f"[green]Fetch complete: {raw_dir}[/green]")
    except Exception as e:
        console.print(f"[red]Error: {e}[/red]")
        raise typer.Exit(code=1)


@app.command()
def normalize(
    data_root: Path = typer.Option(Path("data"), help="Root data directory"),
    snapshot_date: Optional[str] = typer.Option(None, help="Snapshot date (YYYY-MM-DD)"),
):
    """Normalize raw files to typed Parquet tables."""
    from pipelines.normalize import normalize as normalize_pipeline
    
    try:
        publish_dir = normalize_pipeline(data_root=data_root, snapshot_date=snapshot_date)
        console.print(f"[green]Normalize complete: {publish_dir}[/green]")
    except Exception as e:
        console.print(f"[red]Error: {e}[/red]")
        raise typer.Exit(code=1)


@app.command()
def publish(
    data_root: Path = typer.Option(Path("data"), help="Root data directory"),
):
    """Publish Parquet tables to DuckDB and SQLite FTS."""
    from pipelines.publish import publish as publish_pipeline
    
    try:
        publish_dir = publish_pipeline(data_root=data_root)
        console.print(f"[green]Publish complete: {publish_dir}[/green]")
    except Exception as e:
        console.print(f"[red]Error: {e}[/red]")
        raise typer.Exit(code=1)


@app.command()
def update(
    data_root: Path = typer.Option(Path("data"), help="Root data directory"),
    only: Optional[str] = typer.Option(
        None, "--only",
        help="Comma-separated sources to update: faa, ca, acd (default: FAA plus every "
             "source you've imported)"),
):
    """Update all data: FAA fetch → normalize, refresh imported sources, publish.

    Optional sources (e.g. the Canadian register) are only refreshed once you've
    imported them; a source that fails to download keeps its previous copy.
    """
    from pipelines.fetch import fetch as fetch_pipeline
    from pipelines.normalize import normalize as normalize_pipeline
    from pipelines.publish import publish as publish_pipeline
    from pipelines.sources import FAA, parse_only, refresh_optional_sources, set_up_sources

    try:
        selected = parse_only(only)
    except ValueError as e:
        console.print(f"[red]{e}[/red]")
        raise typer.Exit(code=1)
    do_faa = selected is None or FAA in selected
    optional = [s for s in set_up_sources(data_root) if selected is None or s.name in selected]
    steps = (2 if do_faa else 0) + (1 if optional else 0) + 1
    step = 0

    def header(text):
        nonlocal step
        step += 1
        console.print(f"[cyan]Step {step}/{steps}: {text}...[/cyan]")

    console.print("[bold cyan]Running full update pipeline...[/bold cyan]\n")
    
    try:
        if do_faa:
            header("Fetching FAA data")
            fetch_pipeline(data_root=data_root)
            console.print(f"[green]✓ Fetch complete[/green]\n")

            header("Normalizing data")
            normalize_pipeline(data_root=data_root)
            console.print(f"[green]✓ Normalize complete[/green]\n")

        if optional:
            header("Refreshing imported sources (" + ", ".join(s.label for s in optional) + ")")
            refresh_optional_sources(data_root, only=selected)
            console.print()

        header("Publishing to databases")
        publish_pipeline(data_root=data_root)
        console.print(f"[green]✓ Publish complete[/green]\n")
        
        console.print("[bold green]✓ Update complete! Data is now current.[/bold green]")
        
    except Exception as e:
        console.print(f"[red]Error during update: {e}[/red]")
        raise typer.Exit(code=1)


@app.command("import-acd")
def import_acd(
    xlsx_path: Path = typer.Argument(..., help="Path to the FAA ACD .xlsx workbook"),
    data_root: Path = typer.Option(Path("data"), help="Root data directory"),
):
    """Import the FAA Aircraft Characteristics Database as the aircraft_types table.

    Download the workbook from
    https://www.faa.gov/airports/engineering/aircraft_char_database/
    """
    from pipelines.aircraft_types import import_acd as import_acd_pipeline

    try:
        parquet_path = import_acd_pipeline(xlsx_path, data_root=data_root)
        console.print(f"[green]Import complete: {parquet_path}[/green]")
        console.print(
            "[cyan]Try:[/cyan] hangar sql \"SELECT icao_code, model_faa, adg, icao_code_letter "
            "FROM aircraft_types WHERE icao_code IN ('A321', 'B738')\""
        )
    except Exception as e:
        console.print(f"[red]Error: {e}[/red]")
        raise typer.Exit(code=1)


@app.command("import-ccarcs")
def import_ccarcs(
    source_dir: Optional[Path] = typer.Argument(
        None, help="Folder with carscurr.txt and carsownr.txt (omit to download the latest)"),
    data_root: Path = typer.Option(Path("data"), help="Root data directory"),
    include_private_owners: Optional[bool] = typer.Option(
        None, "--include-private-owners/--omit-private-owners",
        help="Keep private owners' names and addresses (default: omit; "
             "if neither is given, the previous import's choice is kept)"),
):
    """Import Transport Canada's Canadian Civil Aircraft Register as ca_aircraft.

    With no folder, downloads the latest register dump from Transport Canada.
    The data is under the Government of Canada open data licence (see the
    download page); reproductions must credit the Government of Canada.
    """
    from pipelines.ccarcs import import_ccarcs as import_ccarcs_pipeline

    try:
        parquet_path = import_ccarcs_pipeline(
            source_dir, data_root=data_root, include_private_owners=include_private_owners)
        console.print(f"[green]Import complete: {parquet_path}[/green]")
        console.print(
            "[cyan]Try:[/cyan] hangar sql \"SELECT registration, model, icao_code, icao_code_letter "
            "FROM ca_aircraft_sized WHERE owner_name = 'Air Canada' LIMIT 10\""
        )
    except Exception as e:
        console.print(f"[red]Error: {e}[/red]")
        raise typer.Exit(code=1)


@app.command("map-types")
def map_types(
    data_root: Path = typer.Option(Path("data"), help="Root data directory"),
):
    """Rebuild the make/model -> ICAO type mapping and show coverage.

    Reads data/sources/icao_type_overrides.csv if present (columns:
    maker_group,model,icao_code,note). Also run automatically by 'hangar publish'.
    """
    from pipelines.type_mapping import map_types as map_types_pipeline

    try:
        stats = map_types_pipeline(data_root=data_root)
    except Exception as e:
        console.print(f"[red]Error: {e}[/red]")
        raise typer.Exit(code=1)

    def pct(n, d):
        return f"{n / d:.1%}" if d else "n/a"

    console.print(
        f"\nAircraft mapped: {stats['mapped']:,} / {stats['aircraft']:,} "
        f"({pct(stats['mapped'], stats['aircraft'])})"
    )
    console.print(
        f"Turbine aircraft mapped: {stats['turbine_mapped']:,} / {stats['turbine']:,} "
        f"({pct(stats['turbine_mapped'], stats['turbine'])})"
    )
    if stats["top_unmapped_turbine"]:
        console.print("\n[cyan]Most common unmapped turbine make/models:[/cyan]")
        for maker, model, n in stats["top_unmapped_turbine"]:
            console.print(f"  {n:>5,}  {maker} / {model}")


@app.command()
def status(
    data_root: Path = typer.Option(Path("data"), help="Root data directory"),
):
    """Show current data status and age."""
    from rich.table import Table
    
    age_info = get_data_age_info(data_root)
    
    if not age_info:
        console.print("[yellow]No data found. Run 'hangar update' to fetch FAA data.[/yellow]")
        return
    
    # Build status table
    table = Table(show_header=False, box=None)
    table.add_column("Field", style="cyan")
    table.add_column("Value", style="white")
    
    table.add_row("Snapshot Date", age_info["snapshot_date"])
    table.add_row("Days Old", str(age_info["days_old"]))
    
    if age_info["age_warning"]:
        table.add_row("Status", "[yellow]⚠️  Stale (30+ days)[/yellow]")
    else:
        table.add_row("Status", "[green]✓ Current[/green]")
    
    console.print("\n[bold]Data Status[/bold]\n")
    console.print(table)
    
    if age_info["age_warning"]:
        console.print(f"\n[yellow]Run 'hangar update' to fetch the latest FAA data[/yellow]")

    from pipelines.sources import sources_status

    optional = sources_status(data_root)
    if optional:
        sources = Table(show_header=True, header_style="bold", box=None, padding=(0, 2))
        sources.add_column("Source")
        sources.add_column("As of")
        sources.add_column("Days old")
        sources.add_column("Notes", style="dim")
        for src in optional:
            sources.add_row(src.label, src.as_of or "?",
                            str(src.age_days) if src.age_days is not None else "?", src.note)
        console.print("\n[bold]Imported sources[/bold]\n")
        console.print(sources)
    
    console.print()


@app.command()
def sql(
    query: str,
    database: Path = typer.Option(Path("data/publish/registry.duckdb"), help="DuckDB database path"),
    output_format: str = typer.Option("table", help="Output format: table, json, csv"),
    case_insensitive: bool = typer.Option(False, "--case-insensitive", "-i", help="Convert LIKE to ILIKE for case-insensitive matching"),
    skip_age_check: bool = typer.Option(False, "--skip-age-check", help="Skip data age warning"),
):
    """Execute SQL query against the registry database.
    
    By default, LIKE is case-sensitive. Use --case-insensitive (-i) to make it case-insensitive,
    or use ILIKE directly in your query for case-insensitive matching.
    
    Example: hangar sql "SELECT * FROM owners WHERE owner_name_std LIKE '%Boeing%'" -i
    """
    import duckdb
    import re
    
    # Show age warning if data is stale
    show_age_warning(skip_age_check)
    
    if not database.exists():
        console.print(f"[red]Database not found: {database}[/red]")
        console.print("[yellow]Run 'hangar publish' first[/yellow]")
        raise typer.Exit(code=1)
    
    try:
        # Convert LIKE to ILIKE for case-insensitive matching if requested
        if case_insensitive:
            # Replace LIKE with ILIKE (case-insensitive), preserving NOT LIKE -> NOT ILIKE
            query = re.sub(r'\bLIKE\b', 'ILIKE', query, flags=re.IGNORECASE)
            console.print(f"[dim]Using case-insensitive matching (LIKE → ILIKE)[/dim]\n")
        
        conn = duckdb.connect(str(database), read_only=True)
        result = conn.execute(query).fetchdf()
        
        if output_format == "json":
            console.print(result.to_json(orient="records", indent=2))
        elif output_format == "csv":
            console.print(result.to_csv(index=False))
        else:
            # Pretty table output with Rich
            from rich.table import Table
            
            def format_cell_value(val):
                """Format cell values for clean display."""
                val_str = str(val)
                # Replace pandas NA/NaT with empty string
                if val_str in ('<NA>', 'NaT', 'nan', 'None'):
                    return ''
                # Strip time from datetime stamps (keep just date)
                if ' 00:00:00' in val_str:
                    return val_str.replace(' 00:00:00', '')
                return val_str
            
            table = Table(show_header=True, header_style="bold cyan")
            
            # Add columns
            for col in result.columns:
                table.add_column(str(col))
            
            # Add rows (limit to 100 for display)
            for idx, row in result.head(100).iterrows():
                table.add_row(*[format_cell_value(val) for val in row])
            
            if len(result) > 100:
                console.print(f"\n[dim]Showing first 100 of {len(result)} rows[/dim]")
            
            console.print(table)
            console.print(f"\n[dim]{len(result)} rows returned[/dim]")
        
        conn.close()
    except Exception as e:
        console.print(f"[red]Query error: {e}[/red]")
        raise typer.Exit(code=1)


def _type_detail_rows(row, type_info) -> list[tuple[str, str]]:
    """Rows for ICAO type, IATA codes and size in `hangar search` output."""
    def val(col):
        v = row.get(col) if hasattr(row, "get") else None
        return None if v is None or pd.isna(v) or v == "" else v

    def fmt_num(v, unit, decimals=1):
        text = f"{v:,.{decimals}f}"
        if decimals:
            text = text.rstrip("0").rstrip(".")  # 146.0 -> 146
        return f"{text} {unit}"

    rows = []
    if not type_info.has_mapping:
        return rows
    icao = val("icao_code")
    if icao is None:
        rows.append(("ICAO Type:", "[dim]not mapped (see 'hangar map-types')[/dim]"))
        return rows
    rows.append(("ICAO Type:", str(icao)))

    if type_info.has_iata:
        specific, groups = val("iata_codes"), val("iata_group_codes")
        if specific or groups:
            parts = []
            if specific:
                parts.append(specific.replace(",", ", "))
            if groups:
                parts.append(f"[dim]group codes: {groups.replace(',', ', ')}[/dim]")
            rows.append(("IATA Codes:", "  ".join(parts)))
        else:
            rows.append(("IATA Codes:", "[dim]none known[/dim]"))

    if not type_info.has_types:
        rows.append(("Size:", "[dim]import the FAA ACD for size ('hangar import-acd')[/dim]"))
        return rows
    if val("icao_code_letter") is None and val("adg") is None:
        rows.append(("Size:", f"[dim]{icao} isn't in the FAA ACD[/dim]"))
        return rows

    size = []
    if val("icao_code_letter"):
        size.append(f"ICAO code {row['icao_code_letter']}")
    if val("adg"):
        size.append(f"ADG {row['adg']}")
    if val("tdg"):
        size.append(f"TDG {row['tdg']}")
    if val("icao_wtc"):
        size.append(f"wake {row['icao_wtc']}")
    rows.append(("Size:", ", ".join(size)))

    if val("wingspan_ft") is not None:
        span = fmt_num(row["wingspan_ft"], "ft")
        if val("wingspan_m") is not None:
            span += f" ({fmt_num(row['wingspan_m'], 'm')})"
        rows.append(("Wingspan:", span))
    if val("length_ft") is not None:
        rows.append(("Length:", fmt_num(row["length_ft"], "ft")))
    if val("tail_height_ft") is not None:
        rows.append(("Tail Height:", fmt_num(row["tail_height_ft"], "ft")))
    if val("mtow_lb") is not None:
        rows.append(("MTOW:", fmt_num(row["mtow_lb"], "lb", 0)))
    return rows


def _search_canada(database: Path, mark: str) -> None:
    """`hangar search` for a Canadian registration (Transport Canada register)."""
    import duckdb
    from rich.table import Table

    from hangarbay.type_info import ca_search_sql, has_table

    conn = duckdb.connect(str(database), read_only=True)
    try:
        if not has_table(conn, "ca_aircraft"):
            console.print(f"[yellow]C-{mark} is a Canadian registration. Import the Canadian "
                          f"register with 'hangar import-ccarcs' to look it up.[/yellow]")
            raise typer.Exit(code=1)
        sql, type_info = ca_search_sql(conn)
        result = conn.execute(sql, [mark]).fetchdf()
    finally:
        conn.close()

    if len(result) == 0:
        console.print(f"[yellow]No aircraft found with Canadian registration C-{mark}[/yellow]")
        return
    row = result.iloc[0]

    def val(col):
        v = row.get(col)
        return None if v is None or pd.isna(v) or v == "" else v

    console.print(f"\n[bold cyan]Aircraft Registration: C-{mark}[/bold cyan] "
                  f"[dim](Transport Canada)[/dim]\n")
    if val("owner_name"):
        console.print(f"[bold]Owner:[/bold] {row['owner_name']}")
        if val("owner_trade_name"):
            console.print(f"[bold]Trade name:[/bold] {row['owner_trade_name']}")
    elif val("owner_type") == "Individual":
        console.print("[bold]Owner:[/bold] [dim]private individual (name omitted at import)[/dim]")
    location = ", ".join(str(v) for v in (val("owner_city"), val("owner_province"), val("owner_country")) if v)
    if location:
        console.print(f"[bold]Location:[/bold] {location}")
    console.print()

    details = Table(show_header=False, box=None, padding=(0, 2))
    details.add_column("Field", style="cyan", no_wrap=True)
    details.add_column("Value", style="white")
    make_model = " ".join(str(v) for v in (val("make"), val("model")) if v)
    if make_model:
        details.add_row("Make & Model:", make_model)
    for label, value in _type_detail_rows(row, type_info):
        details.add_row(label, value)
    for label, col in (("Year Manufactured:", "year_mfr"), ("Serial Number:", "serial_no"),
                       ("Registration Status:", "status"), ("Category:", "category"),
                       ("Purpose:", "purpose"), ("Flight Authority:", "flight_authority"),
                       ("Base:", "base_location"), ("Mode S Code:", "mode_s_code_hex")):
        if val(col) is not None:
            value = row[col]
            details.add_row(label, str(int(value)) if col == "year_mfr" else str(value))
    if val("weight_kg") is not None:
        details.add_row("Takeoff Weight:", f"{row['weight_kg']:,.0f} kg")
    console.print(details)
    console.print()


@app.command()
def search(
    n_number: str,
    skip_age_check: bool = typer.Option(False, "--skip-age-check", help="Skip data age warning"),
):
    """Look up an N-number, or a Canadian registration (C-GTAT) once imported."""
    import duckdb

    from hangarbay.type_info import canadian_mark
    
    # Show age warning if data is stale
    show_age_warning(skip_age_check)
    
    database = Path("data/publish/registry.duckdb")
    if not database.exists():
        console.print(f"[red]Database not found. Run 'hangar publish' first.[/red]")
        raise typer.Exit(code=1)

    mark = canadian_mark(n_number)
    if mark:
        _search_canada(database, mark)
        return
    
    try:
        # Strip leading "N" if present - FAA stores without it
        search_term = n_number.upper()
        if search_term.startswith('N'):
            search_term = search_term[1:]
        
        conn = duckdb.connect(str(database), read_only=True)

        from hangarbay.type_info import search_type_columns, type_info_sql
        type_info = type_info_sql(conn)
        type_columns = "".join(f",\n            {c}" for c in search_type_columns(type_info))
        
        # Get aircraft info with make/model, ICAO type, IATA codes and size
        query = f"""
        SELECT 
            a.n_number,
            a.serial_no,
            m.maker,
            m.model,
            a.year_mfr,
            a.reg_status,
            a.status_date,
            a.reg_expiration,
            r.reg_type,
            r.cert_issue_date,
            a.mode_s_code,
            a.mode_s_code_hex{type_columns}
        FROM aircraft a
        LEFT JOIN aircraft_make_model m ON m.mfr_mdl_code = a.mfr_mdl_code
        LEFT JOIN registrations r ON r.n_number = a.n_number
        {chr(10).join(type_info.joins)}
        WHERE UPPER(a.n_number) = ?
        """
        
        result = conn.execute(query, [search_term]).fetchdf()
        
        if len(result) == 0:
            console.print(f"[yellow]No aircraft found with N-number: {n_number}[/yellow]")
            console.print(f"[dim](Searched for: {search_term})[/dim]")
            conn.close()
            return
        
        # Get owner info
        owner_query = """
        SELECT owner_name_std, address_all_std, city_std, state_std, zip5
        FROM owners
        WHERE UPPER(n_number) = ?
        LIMIT 1
        """
        owner_result = conn.execute(owner_query, [search_term]).fetchdf()
        
        # Format the output nicely
        from rich.panel import Panel
        from rich.table import Table
        from datetime import datetime
        
        row = result.iloc[0]
        display_n_number = f"N{search_term}"
        
        # Decode status codes (from FAA data dictionary)
        status_codes = {
            'V': 'Valid',
            'M': 'Valid - Manufacturer/Dealer',
            'T': 'Valid - Trainee',
            'R': 'Registration Pending',
            'N': 'Non-Citizen Corp (flight hours not reported)',
            'E': 'Revoked by Enforcement',
            'W': 'Invalid/Ineffective',
            'D': 'Expired Dealer',
            'A': 'Triennial Form Mailed',
            'S': 'Second Triennial Form Mailed',
            'X': 'Enforcement Letter',
            'Z': 'Permanent Reserved',
            '1': 'Triennial Form Undeliverable',
            '2': 'N-Number Assigned - Not Yet Registered',
            '3': 'N-Number Assigned (Non Type Certificated) - Not Yet Registered',
            '4': 'N-Number Assigned (Import) - Not Yet Registered',
            '5': 'Reserved N-Number',
            '6': 'Administratively Canceled',
            '7': 'Sale Reported',
            '8': 'Second Triennial Mailed - No Response',
            '9': 'Registration Revoked',
            '10': 'N-Number Assigned - Pending Cancellation',
            '11': 'N-Number Assigned (Amateur) - Pending Cancellation',
            '12': 'N-Number Assigned (Import) - Pending Cancellation',
            '13': 'Registration Expired',
            '14': 'First Notice for Re-Registration',
            '15': 'Second Notice for Re-Registration',
            '16': 'Registration Expired - Pending Cancellation',
            '17': 'Sale Reported - Pending Cancellation',
            '18': 'Sale Reported - Canceled',
            '19': 'Registration Pending - Pending Cancellation',
            '20': 'Registration Pending - Canceled',
            '21': 'Revoked - Pending Cancellation',
            '22': 'Revoked - Canceled',
            '23': 'Expired Dealer - Pending Cancellation',
            '24': 'Third Notice for Re-Registration',
            '25': 'First Notice for Registration Renewal',
            '26': 'Second Notice for Registration Renewal',
            '27': 'Registration Expired',
            '28': 'Third Notice for Registration Renewal',
            '29': 'Registration Expired - Pending Cancellation',
        }
        
        # Type Registrant codes (from FAA data dictionary)
        # Note: These are actually Airworthiness Classification + Operation Codes
        # Format: [Classification][Operation Code(s)]
        # Classification: 1=Standard, 2=Limited, 3=Restricted, 4=Experimental, 
        #                 5=Provisional, 6=Multiple, 7=Primary, 8=Special Flight, 9=Light Sport
        # Common operation codes: N=Normal, U=Utility, A=Acrobatic, T=Transport
        reg_type_codes = {
            # Single digit = Type Registrant (owner type)
            '1': 'Individual',
            '2': 'Partnership',
            '3': 'Corporation',
            '4': 'Co-Owned',
            '5': 'Government',
            '7': 'LLC',
            '8': 'Non-Citizen Corporation',
            '9': 'Non-Citizen Co-Owned',
            # Standard Airworthiness + Operations
            '1N': 'Standard Airworthiness - Normal',
            '1U': 'Standard Airworthiness - Utility',
            '1A': 'Standard Airworthiness - Acrobatic',
            '1T': 'Standard Airworthiness - Transport',
            '1NU': 'Standard Airworthiness - Normal/Utility',
            '1NA': 'Standard Airworthiness - Normal/Acrobatic',
            '1B': 'Standard Airworthiness - Balloon',
            '1G': 'Standard Airworthiness - Glider',
            '1C': 'Standard Airworthiness - Commuter',
            # Experimental (most common)
            '42': 'Experimental - Amateur Built',
            '43': 'Experimental - Exhibition',
            '41': 'Experimental - Research & Development',
            '44': 'Experimental - Racing',
            '45': 'Experimental - Crew Training',
            '47': 'Experimental - Operating Kit Built',
            '48A': 'Experimental - Registered Prior to 01/31/08',
            '48B': 'Experimental - Light-Sport Kit-Built',
            '48C': 'Experimental - Light-Sport Previously Issued Cert',
            '49A': 'Experimental - Unmanned Aircraft R&D',
            '49B': 'Experimental - Unmanned Aircraft Market Survey',
            '49C': 'Experimental - Unmanned Aircraft Crew Training',
            '49D': 'Experimental - Unmanned Aircraft Exhibition',
            # Restricted
            '31': 'Restricted - Agriculture/Pest Control',
            '32': 'Restricted - Aerial Surveying',
            '33': 'Restricted - Aerial Advertising',
            '314': 'Restricted - Forest/Agriculture',
            # Light Sport
            '9A': 'Light Sport - Airplane',
            '9G': 'Light Sport - Glider',
            '9L': 'Light Sport - Lighter than Air',
            # Special permits
            '6131': 'Multiple/Special',
        }
        
        # Format dates nicely
        def format_date(date_val):
            if pd.isna(date_val):
                return "N/A"
            if isinstance(date_val, str):
                date_val = pd.to_datetime(date_val)
            return date_val.strftime("%b %d, %Y")
        
        # Build the display
        console.print(f"\n[bold cyan]Aircraft Registration: {display_n_number}[/bold cyan]\n")
        
        # Owner section (first!)
        if len(owner_result) > 0:
            owner = owner_result.iloc[0]
            if pd.notna(owner['owner_name_std']):
                console.print(f"[bold]Owner:[/bold] {owner['owner_name_std']}")
            if pd.notna(owner['address_all_std']) and owner['address_all_std']:
                console.print(f"[bold]Address:[/bold] {owner['address_all_std']}")
            # Build location string with city, state, zip
            location_parts = []
            if pd.notna(owner['city_std']) and owner['city_std']:
                location_parts.append(owner['city_std'])
            if pd.notna(owner['state_std']) and owner['state_std']:
                location_parts.append(owner['state_std'])
            if location_parts:
                location_str = ", ".join(location_parts)
                if pd.notna(owner['zip5']) and owner['zip5']:
                    location_str += f" {owner['zip5']}"
                console.print(f"[bold]Location:[/bold] {location_str}")
            console.print()
        
        # Aircraft details table
        details = Table(show_header=False, box=None, padding=(0, 2))
        details.add_column("Field", style="cyan", no_wrap=True)
        details.add_column("Value", style="white")
        
        # Make/Model section
        if pd.notna(row['maker']) or pd.notna(row['model']):
            make_model = []
            if pd.notna(row['maker']) and row['maker']:
                make_model.append(str(row['maker']))
            if pd.notna(row['model']) and row['model']:
                make_model.append(str(row['model']))
            if make_model:
                details.add_row("Make & Model:", " ".join(make_model))
        
        for label, value in _type_detail_rows(row, type_info):
            details.add_row(label, value)
        
        if pd.notna(row['year_mfr']):
            details.add_row("Year Manufactured:", str(int(row['year_mfr'])))
        
        if pd.notna(row['serial_no']) and row['serial_no']:
            details.add_row("Serial Number:", str(row['serial_no']))
        
        # Registration details
        if pd.notna(row['reg_status']) and row['reg_status']:
            status_code = str(row['reg_status']).strip()
            status_text = status_codes.get(status_code, status_code)
            details.add_row("Registration Status:", status_text)
        
        if pd.notna(row['reg_type']) and row['reg_type']:
            reg_code = str(row['reg_type']).strip()
            reg_text = reg_type_codes.get(reg_code, f"Code: {reg_code}")
            details.add_row("Certificate Type:", reg_text)
        
        if pd.notna(row['cert_issue_date']):
            details.add_row("Certificate Issue:", format_date(row['cert_issue_date']))
        
        if pd.notna(row['status_date']):
            details.add_row("Status Date:", format_date(row['status_date']))
        
        if pd.notna(row['reg_expiration']):
            details.add_row("Expiration:", format_date(row['reg_expiration']))
        
        # Mode S transponder code
        if pd.notna(row['mode_s_code_hex']) and row['mode_s_code_hex']:
            details.add_row("Mode S Code:", str(row['mode_s_code_hex']))
        
        console.print(details)
        console.print()
        conn.close()
        
    except Exception as e:
        console.print(f"[red]Error: {e}[/red]")
        raise typer.Exit(code=1)


@app.command()
def fleet(
    owner: str,
    state: Optional[str] = typer.Option(None, "--state", help="Filter by state (e.g., CA, TX)"),
    export: Optional[Path] = typer.Option(None, "--export", help="Export results to CSV file"),
    limit: int = typer.Option(0, "--limit", help="Limit results (0 for all, default: unlimited)"),
    size: Optional[str] = typer.Option(
        None, "--size",
        help="ICAO code letter(s): C, C,D or C-E (needs 'hangar import-acd')",
    ),
    iata: Optional[str] = typer.Option(
        None, "--iata", help="IATA aircraft type code(s), e.g. 32B or 32S,7M8",
    ),
    registry: str = typer.Option(
        "all", "--registry",
        help="us (FAA), ca (Transport Canada) or all (Canada once imported)",
    ),
    skip_age_check: bool = typer.Option(False, "--skip-age-check", help="Skip data age warning"),
):
    """Find all aircraft owned by a person or company.
    
    Searches owner names case-insensitively. Use | to search multiple patterns (OR logic).
    
    Examples:
      hangar fleet "United Airlines"
      hangar fleet "LAPD|Los Angeles Police"      # Either pattern
      hangar fleet "United|Delta|American"        # Any of the three
      hangar fleet "LAPD" --state CA
      hangar fleet "Boeing" --export boeing_fleet.csv
      hangar fleet "Delta" --size E-F             # ICAO code letter E or F
      hangar fleet "Delta" --iata 32B,7M8         # A321 or 737 MAX 8
      hangar fleet "Air Canada" --registry ca     # Canadian register only
      hangar fleet "Westjet" --state AB           # provinces by code or name

    --size and --iata only match aircraft whose make/model maps to an ICAO type.
    """
    import duckdb
    
    # Show age warning if data is stale
    show_age_warning(skip_age_check)
    
    database = Path("data/publish/registry.duckdb")
    if not database.exists():
        console.print(f"[red]Database not found. Run 'hangar publish' first.[/red]")
        raise typer.Exit(code=1)
    
    try:
        conn = duckdb.connect(str(database), read_only=True)
        
        from hangarbay.fleet_query import build_fleet_query

        try:
            sql_query, params = build_fleet_query(
                conn, owner, state=state, size=size, iata=iata, limit=limit, registry=registry
            )
        except ValueError as e:
            conn.close()
            console.print(f"[red]{e}[/red]")
            raise typer.Exit(code=1)

        result = conn.execute(sql_query, params).fetchdf()
        
        if len(result) == 0:
            console.print(f"[yellow]No aircraft found for owner: {owner}[/yellow]")
            filters = [f"state: {state}" if state else None,
                       f"size: {size}" if size else None,
                       f"IATA: {iata}" if iata else None]
            filters = [f for f in filters if f]
            if filters:
                console.print(f"[yellow](filtered by {', '.join(filters)})[/yellow]")
            conn.close()
            return
        
        # Show header with total
        console.print(f"\n[bold cyan]Fleet search: {owner}[/bold cyan]")
        console.print(f"[dim]Found {len(result)} aircraft[/dim]\n")
        
        # Show aircraft list
        from rich.table import Table
        table = Table(show_header=True, header_style="bold cyan")
        table.add_column("Registration")
        table.add_column("Owner")
        table.add_column("Make & Model")
        has_type = "icao_code" in result.columns
        has_size = "icao_code_letter" in result.columns
        if has_type:
            table.add_column("Type")
        if has_size:
            table.add_column("Size")
        table.add_column("Year")
        table.add_column("Status")
        table.add_column("Location")
        
        display_limit = 50
        for idx, row in result.head(display_limit).iterrows():
            n_num = str(row['registration']) if pd.notna(row['registration']) else ""
            
            owner_name = str(row['owner_name']) if pd.notna(row['owner_name']) else ""
            
            make_model = []
            if pd.notna(row['maker']) and row['maker']:
                make_model.append(str(row['maker']))
            if pd.notna(row['model']) and row['model']:
                make_model.append(str(row['model']))
            make_model_str = " ".join(make_model) if make_model else ""
            
            year = str(int(row['year_mfr'])) if pd.notna(row['year_mfr']) else ""
            status = str(row['reg_status']) if pd.notna(row['reg_status']) else ""
            
            location = []
            if pd.notna(row['city']) and row['city']:
                location.append(str(row['city']))
            if pd.notna(row['state']) and row['state']:
                location.append(str(row['state']))
            location_str = ", ".join(location) if location else ""
            
            type_cells = []
            if has_type:
                type_cells.append(str(row['icao_code']) if pd.notna(row['icao_code']) else "")
            if has_size:
                size_parts = [str(row[c]) for c in ('icao_code_letter', 'adg') if pd.notna(row[c])]
                type_cells.append(" / ".join(size_parts))

            table.add_row(n_num, owner_name, make_model_str, *type_cells, year, status, location_str)
        
        console.print(table)
        
        if len(result) > display_limit:
            console.print(f"\n[dim]Showing first {display_limit} of {len(result)} aircraft[/dim]")
        
        # Show summary stats after the table
        console.print()
        unique_owners = result['owner_name'].nunique()
        if unique_owners > 1:
            console.print(f"[cyan]Unique owners:[/cyan] {unique_owners}")
        
        valid = int(result['reg_status'].isin(['Valid', 'Registered']).sum())
        if valid:
            console.print(f"[cyan]Valid registrations:[/cyan] {valid}")
        registries = result['registry'].value_counts()
        if len(registries) > 1:
            console.print(f"[cyan]By registry:[/cyan] "
                          + ", ".join(f"{k} {v}" for k, v in registries.items()))
        
        unique_makers = result[result['maker'].notna()]['maker'].nunique()
        if unique_makers > 0:
            console.print(f"[cyan]Manufacturers:[/cyan] {unique_makers}")
        
        if limit > 0 and len(result) == limit:
            console.print(f"[yellow]⚠ Results limited to {limit}. Use --limit 0 for all results.[/yellow]")
        
        # Export if requested
        if export:
            result_export = result.copy()
            # Add N prefix for export (Canadian rows have no N-number)
            has_n = result_export['n_number'].notna()
            result_export.loc[has_n, 'n_number'] = 'N' + result_export.loc[has_n, 'n_number'].astype(str)
            result_export.to_csv(export, index=False)
            console.print(f"\n[green]✓ Exported to {export}[/green]")
        
        console.print()
        conn.close()
        
    except typer.Exit:
        raise
    except Exception as e:
        console.print(f"[red]Error: {e}[/red]")
        raise typer.Exit(code=1)


@app.command()
def version():
    """Show hangarbay version."""
    from hangarbay import __version__
    console.print(f"hangarbay version {__version__}")


if __name__ == "__main__":
    app()

