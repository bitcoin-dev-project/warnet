import json
from typing import Optional

import click

from .k8s import (
    get_default_namespace_or,
    get_pod,
)
from .process import run_command


@click.group(name="ln")
def ln():
    """Control running lightning nodes"""


@ln.command(context_settings={"ignore_unknown_options": True})
@click.argument("pod", type=str)
@click.argument("method", type=str)
@click.argument("params", type=str, nargs=-1)  # this will capture all remaining arguments
@click.option("--namespace", default=None, show_default=True)
def rpc(pod: str, method: str, params: str, namespace: Optional[str]):
    """
    Call lightning cli rpc <command> on <ln pod name>
    """
    print(_rpc(pod, method, params, namespace))


def _rpc(
    pod_name: str,
    method: str,
    params: tuple[str, ...] | list[str] | str = "",
    namespace: Optional[str] = None,
):
    namespace = get_default_namespace_or(namespace)
    pod = get_pod(pod_name, namespace)
    chain = pod.metadata.labels["chain"]
    ln_client = ["lncli", "--network", chain]
    app_name = pod.metadata.labels["app.kubernetes.io/name"]
    if "cln" in app_name:
        ln_client = ["lightning-cli", "--network", chain]
    elif "eclair" in app_name:
        # Password is set by eclair.api.password in the eclair chart
        ln_client = ["eclair-cli", "-p", "21satoshi"]
    elif "ldk" in app_name:
        ln_client = ["ldk-server-cli"]
    extra = params.split() if isinstance(params, str) else [str(p) for p in params]
    cmd = ["kubectl", "-n", namespace, "exec", pod_name, "--", *ln_client, method, *extra]
    return run_command(cmd)


@ln.command()
@click.argument("pod", type=str)
def pubkey(
    pod: str,
):
    """
    Get lightning node pub key from <ln pod name>
    """
    print(_pubkey(pod))


def _pubkey(pod_name: str):
    pod = get_pod(pod_name)
    if "ldk" in pod.metadata.labels["app.kubernetes.io/name"]:
        return json.loads(_rpc(pod_name, "get-node-info"))["node_id"]
    info = _rpc(pod_name, "getinfo")
    pubkey_key = "identity_pubkey"
    if "cln" in pod.metadata.labels["app.kubernetes.io/name"]:
        pubkey_key = "id"
    if "eclair" in pod.metadata.labels["app.kubernetes.io/name"]:
        pubkey_key = "nodeId"
    return json.loads(info)[pubkey_key]


@ln.command()
@click.argument("pod", type=str)
def host(
    pod: str,
):
    """
    Get lightning node host from <ln pod name>
    """
    print(_host(pod))


def _host(pod_name: str):
    pod = get_pod(pod_name)
    if "ldk" in pod.metadata.labels["app.kubernetes.io/name"]:
        # Reachable by service name, like eclair
        return f"{pod.metadata.name}.{pod.metadata.namespace}"
    info = _rpc(pod_name, "getinfo")
    if "cln" in pod.metadata.labels["app.kubernetes.io/name"]:
        return json.loads(info)["alias"]
    elif "eclair" in pod.metadata.labels["app.kubernetes.io/name"]:
        # Eclair does not announce an address, it is reachable by service name
        return f"{pod.metadata.name}.{pod.metadata.namespace}"
    else:
        uris = json.loads(info)["uris"]
        if uris and len(uris) >= 0:
            return uris[0].split("@")[1]
        else:
            return ""
