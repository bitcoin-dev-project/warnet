import os
import random
import sys
from pathlib import Path

import click
import yaml
from rich import print
from rich.console import Console
from rich.table import Table

from .constants import (
    DEFAULT_IMAGE_REPO,
    DEFAULT_TAG,
    FORK_OBSERVER_RPCAUTH,
    SUPPORTED_TAGS,
)
from .ln_import import _import_network, import_network

__all__ = [
    "_import_network",
    "create",
    "custom_graph",
    "import_network",
    "inquirer_create_network",
]


def custom_graph(
    tanks: list,
    datadir: Path,
    fork_observer: bool,
    fork_obs_query_interval: int,
    caddy: bool,
    logging: bool,
):
    try:
        datadir.mkdir(parents=False, exist_ok=False)
    except FileExistsError as e:
        print(e)
        print("Exiting network builder without overwriting")
        sys.exit(1)

    nodes = []
    connections = set()
    total_count = sum(int(entry["count"]) for entry in tanks)
    index = 0

    for entry in tanks:
        for _ in range(int(entry["count"])):
            if ":" in entry["version"] and "/" in entry["version"]:
                repo, tag = entry["version"].split(":")
                image = {"repository": repo, "tag": tag}
            else:
                image = {"tag": entry["version"]}
            node = {"name": f"tank-{index:04d}", "addnode": [], "image": image}

            available_nodes = list(range(total_count))
            available_nodes.remove(index)
            for count in range(min(int(entry["connections"]), len(available_nodes))):
                if count == 0:
                    next_node = (index + 1) % total_count
                    node["addnode"].append(f"tank-{next_node:04d}")
                    connections.add((index, next_node))
                    if next_node in available_nodes:
                        available_nodes.remove(next_node)
                else:
                    random_node = random.choice(available_nodes)
                    if (random_node, index) not in connections:
                        node["addnode"].append(f"tank-{random_node:04d}")
                        connections.add((index, random_node))
                        available_nodes.remove(random_node)

            nodes.append(node)
            index += 1

    network_yaml_data = {
        "nodes": nodes,
        "fork_observer": {
            "enabled": fork_observer,
            "configQueryInterval": fork_obs_query_interval,
        },
        "caddy": {"enabled": caddy},
    }

    with open(os.path.join(datadir, "network.yaml"), "w") as f:
        yaml.dump(network_yaml_data, f, default_flow_style=False)

    defaults_yaml_content = {
        "chain": "regtest",
        "image": {
            "repository": DEFAULT_IMAGE_REPO,
            "pullPolicy": "IfNotPresent",
        },
        "defaultConfig": f"rpcauth={FORK_OBSERVER_RPCAUTH}\n"
        + "rpcwhitelist=forkobserver:getchaintips,getblockheader,getblockhash,getblock,getnetworkinfo\n"
        + "rpcwhitelistdefault=0\n"
        + "debug=rpc\n",
        "collectLogs": logging,
        "metricsExport": logging,
    }

    with open(os.path.join(datadir, "node-defaults.yaml"), "w") as f:
        yaml.dump(defaults_yaml_content, f, default_flow_style=False, sort_keys=False)

    click.echo(
        f"Project '{datadir}' has been created with 'network.yaml' and 'node-defaults.yaml'."
    )


def _prompt_positive_int(message: str, default: int, allow_zero: bool = False) -> int:
    while True:
        value = click.prompt(
            click.style(message, fg="blue", bold=True),
            type=int,
            default=default,
        )
        if value > 0 or (allow_zero and value == 0):
            return value
        click.secho("Please enter a valid number.", fg="yellow")


def _prompt_version() -> str:
    click.echo(f"Supported tags: {', '.join(SUPPORTED_TAGS)}")
    while True:
        version = click.prompt(
            click.style(
                "Which version would you like to add to network? (tag or repo/image:tag)",
                fg="blue",
                bold=True,
            ),
            default=DEFAULT_TAG,
        ).strip()
        if version in SUPPORTED_TAGS or ("/" in version and ":" in version):
            return version
        click.secho(
            "Enter one of the supported tags or a custom dockerhub repository/image:tag.",
            fg="yellow",
        )


def inquirer_create_network(project_path: Path):
    try:
        network_name = ""
        while not network_name:
            network_name = click.prompt(
                click.style("Enter your network name", fg="blue", bold=True)
            ).strip()

        tanks = []
        while True:
            table = Table(
                title="Current Network Population", show_header=True, header_style="magenta"
            )
            table.add_column("Version", style="cyan")
            table.add_column("Count", style="green")
            table.add_column("Connections", style="green")

            for entry in tanks:
                table.add_row(entry["version"], str(entry["count"]), str(entry["connections"]))

            Console().print(table)

            how_many = _prompt_positive_int(
                "How many nodes to add? (0 = done)", default=12, allow_zero=True
            )
            if how_many == 0:
                break

            version = _prompt_version()
            how_many_conn = _prompt_positive_int(
                "How many connections would you like each of these nodes to have?",
                default=8,
                allow_zero=True,
            )

            tanks.append(
                {
                    "version": version,
                    "count": str(how_many),
                    "connections": str(how_many_conn),
                }
            )

        fork_observer = click.prompt(
            click.style(
                "\nWould you like to enable fork-observer on the network?", fg="blue", bold=True
            ),
            type=bool,
            default=True,
        )
        fork_observer_query_interval = 20
        if fork_observer:
            fork_observer_query_interval = click.prompt(
                click.style(
                    "\nHow often would you like fork-observer to query node status (seconds)?",
                    fg="blue",
                    bold=True,
                ),
                type=int,
                default=20,
            )

        logging = click.prompt(
            click.style(
                "\nWould you like to enable grafana logging on the network?", fg="blue", bold=True
            ),
            type=bool,
            default=False,
        )
    except click.Abort:
        click.secho("Setup cancelled by user.", fg="yellow")
        return False

    caddy = fork_observer | logging
    custom_network_path = project_path / "networks" / network_name
    click.secho("\nGenerating custom network...", fg="yellow", bold=True)
    custom_graph(
        tanks,
        custom_network_path,
        fork_observer,
        fork_observer_query_interval,
        caddy,
        logging,
    )
    return custom_network_path


@click.command()
def create():
    """Create a new warnet network"""
    try:
        project_path = Path(os.getcwd())
        if not (project_path / "networks").exists():
            click.secho(
                "The current directory does not have a 'networks' directory. Please run 'warnet init' or 'warnet new' first.",
                fg="red",
                bold=True,
            )
            return False
        custom_network_path = inquirer_create_network(project_path)
        if not custom_network_path:
            return False
        click.secho("\nNew network created successfully!", fg="green", bold=True)
        click.echo("\nRun the following command to deploy this network:")
        click.echo(f"warnet deploy {custom_network_path}")
    except Exception as e:
        click.echo(f"{e}\n\n")
        click.secho(f"An error occurred while creating a new network:\n\n{e}\n\n", fg="red")
        click.secho(
            "Please report the above context to https://github.com/bitcoin-dev-project/warnet/issues",
            fg="yellow",
        )
        return False
