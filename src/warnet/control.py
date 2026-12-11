import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed

import click
from rich import print
from rich.console import Console
from rich.table import Table

from .k8s import (
    can_delete_pods,
    delete_persistent_volume_claim,
    delete_pod,
    delete_release_secrets,
    get_namespaces,
    get_persistent_volume_claims,
    get_pods,
)
from .logs import _logs, logs
from .process import run_command
from .scenarios import _run, run, stop, stop_all_scenarios, stop_scenario
from .snapshot import snapshot

__all__ = [
    "_logs",
    "_run",
    "down",
    "logs",
    "run",
    "snapshot",
    "stop",
    "stop_all_scenarios",
    "stop_scenario",
]

console = Console()

# helm list returns at most 256 releases by default, warnet down missed the rest
HELM_LIST_MAX = 100_000


@click.command()
def down():
    """Bring down a running warnet carefully.

    Interactive: shows a table of all Helm releases that will be destroyed and
    asks for confirmation. If Persistent Volume Claims (PVCs) exist, also asks
    whether to delete them. Answering 'n' to the PVC prompt preserves
    persistent node data across redeployments.
    """
    if not can_delete_pods():
        click.secho("You do not have permission to bring down the network.", fg="red")
        return

    def uninstall_release(namespace, release_name):
        cmd = ["helm", "uninstall", release_name, "--namespace", namespace, "--wait"]
        print(f"Initiating uninstall of {release_name} in namespace {namespace}")
        return subprocess.run(cmd, capture_output=True, text=True)

    namespaces = get_namespaces()
    release_list: list[dict[str, str]] = []
    pvc_list: list[dict[str, str]] = []
    for v1namespace in namespaces:
        namespace = v1namespace.metadata.name
        result = run_command(
            ["helm", "list", "--namespace", namespace, "-o", "json", "--max", str(HELM_LIST_MAX)]
        )
        if result:
            for release in json.loads(result):
                release_list.append({"namespace": namespace, "name": release["name"]})

            for pvc in get_persistent_volume_claims(namespace):
                pvc_list.append({"namespace": namespace, "name": pvc.metadata.name})

    click.secho("Preparing to bring down the running Warnet...", fg="yellow")

    table = Table(title="PODS TO DESTROY", show_header=True, header_style="bold red")
    table.add_column("Namespace", style="red")
    table.add_column("Name", style="red")
    for release in release_list:
        table.add_row(release["namespace"], release["name"])
    console.print(table)
    click.secho("PODS WILL BE DESTROYED FOREVER IF YOU TYPE 'y'", fg="red", bg="white")

    try:
        confirmed = click.confirm(
            click.style("Do you want to bring down the running Warnet?", fg="yellow"),
            default=False,
        )
    except click.Abort:
        click.secho("Operation cancelled by user.", fg="yellow")
        sys.exit(0)
    if confirmed:
        click.secho("Bringing down the warnet...", fg="yellow")
    else:
        click.secho("Operation cancelled by user", fg="yellow")
        sys.exit(0)

    delete_pvcs = False
    if pvc_list:
        table = Table(
            title="Persistent Volume Claims to be destroyed",
            show_header=True,
            header_style="bold red",
        )
        table.add_column("Namespace", style="red")
        table.add_column("Name", style="red")
        for pvc in pvc_list:
            table.add_row(pvc["namespace"], pvc["name"])
        console.print(table)
        try:
            delete_pvcs = click.confirm(
                click.style(
                    "Do you also want to delete all PVCs containing persistent node data?",
                    fg="yellow",
                ),
                default=False,
            )
        except click.Abort:
            delete_pvcs = False

    with ThreadPoolExecutor(max_workers=10) as executor:
        futures = [
            executor.submit(uninstall_release, release["namespace"], release["name"])
            for release in release_list
        ]
        for future in as_completed(futures):
            result = future.result()
            if result.returncode == 0:
                console.print(f"[yellow]{result.stdout[:-1]}[/yellow]")
            else:
                console.print(f"[red]{result.stderr[:-1]}\n\tcmd: {result.args}[/red]")

    with ThreadPoolExecutor(max_workers=10) as executor:
        futures = [
            executor.submit(delete_pod, pod.metadata.name, pod.metadata.namespace)
            for pod in get_pods()
        ]
        if delete_pvcs:
            futures.extend(
                executor.submit(delete_persistent_volume_claim, pvc["name"], pvc["namespace"])
                for pvc in pvc_list
            )
        futures.extend(
            executor.submit(delete_release_secrets, release["name"], release["namespace"])
            for release in release_list
        )
        for future in as_completed(futures):
            e = future.exception()
            if e and e.status != 404:
                console.print(f"[red]{e}[/red]")

    console.print("[bold yellow]Teardown process initiated for all components.[/bold yellow]")
    console.print("[bold yellow]Note: Some processes may continue in the background.[/bold yellow]")
    console.print("[bold green]Warnet teardown process completed.[/bold green]")
