import io
import subprocess
import sys
import time
import zipapp
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Optional

import click
from rich import print
from rich.console import Console
from rich.prompt import Confirm, Prompt
from rich.table import Table

from .constants import COMMANDER_CHART
from .k8s import (
    delete_pod,
    get_default_namespace,
    get_default_namespace_or,
    get_mission,
    wait_for_init,
    wait_for_pod,
    write_file_to_container,
)
from .logs import _logs

console = Console()


@click.command()
@click.argument("scenario_name", required=False)
def stop(scenario_name):
    """Stop a running scenario or all scenarios.

    If scenario_name is omitted, an interactive menu lists all running
    scenarios. Enter the number to stop one, 'a' to stop all, or 'q' to quit.
    """
    active_scenarios = [sc.metadata.name for sc in get_mission("commander")]

    if not active_scenarios:
        console.print("[bold red]No active scenarios found.[/bold red]")
        return

    if not scenario_name:
        table = Table(title="Active Scenarios", show_header=True, header_style="bold magenta")
        table.add_column("Number", style="cyan", justify="right")
        table.add_column("Scenario Name", style="green")

        for idx, name in enumerate(active_scenarios, 1):
            table.add_row(str(idx), name)

        console.print(table)

        choices = [str(i) for i in range(1, len(active_scenarios) + 1)] + ["a", "q"]
        choice = Prompt.ask(
            "[bold yellow]Enter the number of the scenario to stop, 'a' to stop all, or 'q' to quit[/bold yellow]",
            choices=choices,
            show_choices=False,
        )

        if choice == "q":
            console.print("[bold blue]Operation cancelled.[/bold blue]")
            return
        elif choice == "a":
            if Confirm.ask("[bold red]Are you sure you want to stop all scenarios?[/bold red]"):
                stop_all_scenarios(active_scenarios)
            else:
                console.print("[bold blue]Operation cancelled.[/bold blue]")
            return

        scenario_name = active_scenarios[int(choice) - 1]

    if scenario_name not in active_scenarios:
        console.print(f"[bold red]No active scenario found with name: {scenario_name}[/bold red]")
        return

    stop_scenario(scenario_name)


def stop_scenario(scenario_name):
    """Stop a single scenario using Helm"""
    # Stop the pod immediately (faster than uninstalling)
    namespace = get_default_namespace()
    try:
        delete_pod(scenario_name, namespace=namespace, grace_period_seconds=0)
        console.print(f"[bold green]Successfully stopped scenario: {scenario_name}[/bold green]")
    except Exception as e:
        console.print(f"[bold red]Failed to stop scenario {scenario_name}: {e}[/bold red]")

    # Then uninstall via helm (non-blocking)
    subprocess.Popen(
        ["helm", "uninstall", scenario_name, "--namespace", namespace, "--wait=false"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    console.print(
        f"[bold yellow]Initiated helm uninstall for release: {scenario_name}[/bold yellow]"
    )


def stop_all_scenarios(scenarios) -> None:
    """Stop all active scenarios in parallel."""
    with (
        console.status("[bold yellow]Stopping all scenarios...[/bold yellow]"),
        ThreadPoolExecutor(max_workers=min(10, len(scenarios))) as executor,
    ):
        futures = {executor.submit(stop_scenario, sc): sc for sc in scenarios}
        for future in as_completed(futures):
            future.result()
            console.print(f"[bold green]Stopped scenario: {futures[future]}[/bold green]")

    console.print("[bold green]All scenarios have been stopped.[/bold green]")


@click.command(context_settings={"ignore_unknown_options": True})
@click.argument("scenario_file", type=click.Path(exists=True, file_okay=True, dir_okay=False))
@click.option(
    "--debug",
    is_flag=True,
    default=False,
    help="Stream scenario output and delete container when stopped",
)
@click.option(
    "--source_dir", type=click.Path(exists=True, file_okay=False, dir_okay=True), required=False
)
@click.argument("additional_args", nargs=-1, type=click.UNPROCESSED)
@click.option("--admin", is_flag=True, default=False, show_default=False)
@click.option("--namespace", default=None, show_default=True)
def run(
    scenario_file: str,
    debug: bool,
    source_dir,
    additional_args: tuple[str],
    admin: bool,
    namespace: Optional[str],
):
    """
    Run a scenario from a file.

    Pass `-- --help` to print that scenario's argument help without deploying a pod.

    Use --source_dir to bundle a directory of helper modules into the commander pod.
    Use --admin to grant cross-namespace node access (requires admin kubeconfig context).
    Use --debug to stream logs and delete the pod when the scenario exits.
    """
    return _run(scenario_file, debug, source_dir, additional_args, admin, namespace)


def _run(
    scenario_file: str,
    debug: bool,
    source_dir,
    additional_args: tuple[str],
    admin: bool,
    namespace: Optional[str],
) -> str:
    namespace = get_default_namespace_or(namespace)

    scenario_path = Path(scenario_file).resolve()
    scenario_dir = scenario_path.parent if not source_dir else Path(source_dir).resolve()
    scenario_name = scenario_path.stem

    if additional_args and ("--help" in additional_args or "-h" in additional_args):
        return subprocess.run([sys.executable, scenario_path, "--help"])

    name = f"commander-{scenario_name.replace('_', '')}-{int(time.time())}"

    # Create in-memory buffer to store python archive instead of writing to disk
    archive_buffer = io.BytesIO()

    # No need to copy the entire scenarios/ directory into the archive
    def archive_filter(path):
        if any(needle in str(path) for needle in [".pyc", ".csv", ".DS_Store"]):
            return False
        if any(
            needle in str(path)
            for needle in [
                "__init__.py",
                "commander.py",
                "test_framework",
                "ln_framework",
                scenario_path.name,
            ]
        ):
            print(f"Including: {path}")
            return True
        return False

    relative_path = scenario_path.relative_to(scenario_dir)
    relative_name = relative_path.with_suffix("")
    module_name = ".".join(relative_name.parts)
    zipapp.create_archive(
        source=scenario_dir,
        target=archive_buffer,
        main=f"{module_name}:main",
        compressed=True,
        filter=archive_filter,
    )

    archive_buffer.seek(0)
    archive_data = archive_buffer.read()

    # Start the commander pod with python and init containers
    try:
        helm_command = [
            "helm",
            "upgrade",
            "--install",
            "--namespace",
            namespace,
            "--set",
            f"fullnameOverride={name}",
        ]
        if admin:
            helm_command.extend(["--set", "admin=true"])
        if additional_args:
            helm_command.extend(["--set", f"args={' '.join(additional_args)}"])
        helm_command.extend([name, COMMANDER_CHART])

        result = subprocess.run(helm_command, check=True, capture_output=True, text=True)
        if result.returncode == 0:
            print(f"Successfully deployed scenario commander: {scenario_name}")
            print(f"Commander pod name: {name}")
        else:
            print(f"Failed to deploy scenario commander: {scenario_name}")
            print(f"Error: {result.stderr}")

    except subprocess.CalledProcessError as e:
        print(f"Failed to deploy scenario commander: {scenario_name}")
        print(f"Error: {e.stderr}")
        return None
    except FileNotFoundError as e:
        click.secho(e)
        click.secho("Please install Helm, or run `warnet setup`.", fg="red")
        return None

    # Upload scenario files and network data to the init container
    wait_for_init(name, namespace=namespace)
    if write_file_to_container(
        name, "init", "/shared/archive.pyz", archive_data, namespace=namespace
    ):
        print(f"Successfully uploaded scenario data to commander: {scenario_name}")

    if debug:
        print("Waiting for commander pod to start...")
        wait_for_pod(name, namespace=namespace)
        _logs(pod_name=name, follow=True, namespace=namespace)
        print("Deleting pod...")
        delete_pod(name, namespace=namespace)

    return name
