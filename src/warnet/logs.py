from typing import Optional

import click
from kubernetes.client.models import V1Pod
from rich import print
from rich.console import Console
from rich.prompt import Prompt
from rich.table import Table

from .constants import (
    BITCOINCORE_CONTAINER,
    COMMANDER_CONTAINER,
    COMMANDER_MISSION,
    TANK_MISSION,
)
from .k8s import get_default_namespace_or, get_mission, get_pod, pod_log

console = Console()


@click.command()
@click.argument("pod_name", type=str, default="")
@click.option("--follow", "-f", is_flag=True, default=False, help="Follow logs")
@click.option("--namespace", type=str, default=None, show_default=True)
def logs(pod_name: str, follow: bool, namespace: Optional[str]):
    """Show the logs of a pod.

    If pod_name is omitted, an interactive menu lists all available commander
    and tank pods sorted by creation time, most recent first.
    """
    return _logs(pod_name, follow, namespace)


def _logs(pod_name: str, follow: bool, namespace: Optional[str] = None):
    namespace = get_default_namespace_or(namespace)

    def format_pods(pods: list[V1Pod]) -> list[str]:
        sorted_pods = sorted(pods, key=lambda pod: pod.metadata.creation_timestamp, reverse=True)
        return [f"{pod.metadata.name}: {pod.metadata.namespace}" for pod in sorted_pods]

    if pod_name == "":
        try:
            pod_list = []
            pod_list.extend(format_pods(get_mission(COMMANDER_MISSION)))
            pod_list.extend(format_pods(get_mission(TANK_MISSION)))
        except Exception as e:
            print(f"Could not fetch any pods in namespace ({namespace}): {e}")
            return

        if not pod_list:
            print(f"Could not fetch any pods in namespace ({namespace})")
            return

        table = Table(title="Available Pods", show_header=True, header_style="bold magenta")
        table.add_column("Number", style="cyan", justify="right")
        table.add_column("Pod", style="green")
        for idx, entry in enumerate(pod_list, 1):
            table.add_row(str(idx), entry)
        console.print(table)

        choices = [str(i) for i in range(1, len(pod_list) + 1)] + ["q"]
        choice = Prompt.ask(
            "[bold yellow]Enter the number of the pod to view logs, or 'q' to quit[/bold yellow]",
            choices=choices,
            show_choices=False,
        )
        if choice == "q":
            return
        pod_name, namespace = pod_list[int(choice) - 1].split(": ")

    try:
        pod = get_pod(pod_name, namespace=namespace)
        eligible_container_names = [BITCOINCORE_CONTAINER, COMMANDER_CONTAINER]
        available_container_names = [container.name for container in pod.spec.containers]
        container_name = next(
            (name for name in available_container_names if name in eligible_container_names),
            None,
        )
        if not container_name:
            print("Could not determine primary container.")
            return
    except Exception as e:
        print(f"Error getting pods. Could not determine primary container: {e}")
        return

    try:
        stream = pod_log(
            pod_name, container_name=container_name, namespace=namespace, follow=follow
        )
        for line in stream:
            click.echo(line.decode("utf-8").rstrip())
    except Exception as e:
        print(e)
    except KeyboardInterrupt:
        print("Interrupted streaming log!")
