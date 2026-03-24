#!/usr/bin/env python3
"""ArcGIS to GeoServer import CLI.

Thin wrapper around core.py — all logic lives there.
"""

import click
from rich.console import Console
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.table import Table

import core

console = Console()


@click.group()
def cli():
    """ArcGIS -> GeoServer import tool."""
    pass


@cli.command()
@click.option("--service-url", required=True, help="ArcGIS REST MapServer URL")
def discover(service_url):
    """Discover layers in an ArcGIS REST service."""
    console.print(Panel(f"[bold]Discovering layers[/bold]\n{service_url}", border_style="cyan"))

    try:
        layers = core.discover_layers(service_url)
    except Exception as exc:
        console.print(f"[red]Error: {exc}[/red]")
        raise SystemExit(1)

    if not layers:
        console.print("[yellow]No layers found.[/yellow]")
        return

    table = Table(title="ArcGIS Service Layers", show_lines=True)
    table.add_column("ID", style="cyan", justify="right")
    table.add_column("Name", style="green")
    table.add_column("Type", style="magenta")
    table.add_column("Geometry", style="yellow")
    table.add_column("Fields", justify="right")
    for lyr in layers:
        table.add_row(
            str(lyr["id"]), lyr["name"], lyr["type"],
            lyr.get("geometryType") or "—", str(lyr["fieldCount"]),
        )
    console.print(table)


@cli.command("import")
@click.option("--service-url", required=True, help="ArcGIS REST MapServer URL")
@click.option("--layers", required=True, help="Comma-separated layer IDs")
@click.option("--workspace", default="arcgis_import", help="GeoServer workspace")
def import_cmd(service_url, layers, workspace):
    """Import ArcGIS layers into PostGIS + GeoServer."""
    layer_ids = [int(x.strip()) for x in layers.split(",")]
    console.print(Panel(
        f"[bold]Importing {len(layer_ids)} layer(s)[/bold]\n"
        f"Source: {service_url}\nWorkspace: {workspace}",
        border_style="green"))

    results = core.import_layers(service_url, layer_ids, workspace)

    summary = Table(title="Import Summary", show_lines=True)
    summary.add_column("Layer ID", justify="right")
    summary.add_column("Name")
    summary.add_column("Status")
    summary.add_column("Message")
    for r in results:
        color = "green" if r["status"] == "imported" else "red"
        summary.add_row(
            str(r["layer_id"]),
            r.get("name", "?"),
            f"[{color}]{r['status']}[/{color}]",
            r.get("message", r.get("error", "")),
        )
    console.print(summary)


@cli.command()
@click.option("--service-url", required=True, help="ArcGIS REST MapServer URL")
@click.option("--workspace", default="arcgis_import", help="GeoServer workspace")
def compare(service_url, workspace):
    """Compare ArcGIS vs GeoServer API endpoints."""
    service_url = service_url.rstrip("/")
    gs = core.GEOSERVER_URL

    table = Table(title="API Endpoint Comparison", show_lines=True)
    table.add_column("Protocol", style="bold")
    table.add_column("ArcGIS", style="yellow")
    table.add_column("GeoServer", style="green")
    table.add_row("Tile Service",
                  f"{service_url}/tile/{{z}}/{{y}}/{{x}}",
                  f"{gs}/gwc/service/tms/1.0.0/{workspace}:LAYER@EPSG:900913@png/{{z}}/{{x}}/{{y}}.png")
    table.add_row("WMS GetMap",
                  f"{service_url}/export?bbox=...&format=png&f=image",
                  f"{gs}/{workspace}/wms?service=WMS&request=GetMap&layers={workspace}:LAYER&...")
    table.add_row("WMTS",
                  f"{service_url}/WMTS/1.0.0/WMTSCapabilities.xml",
                  f"{gs}/gwc/service/wmts?REQUEST=GetCapabilities")
    table.add_row("WFS GetFeature",
                  f"{service_url}/0/query?where=1=1&f=geojson",
                  f"{gs}/{workspace}/wfs?service=WFS&request=GetFeature&typeName={workspace}:LAYER&outputFormat=application/json")
    console.print(table)


if __name__ == "__main__":
    cli()
