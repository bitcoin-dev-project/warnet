import json
from typing import Optional

import click

from .constants import ECLAIR_API_PASSWORD, LN_IMPLS
from .k8s import (
    get_default_namespace_or,
    get_pod,
)
from .process import run_command


def detect_ln_impl(pod) -> str:
    """Return the Lightning implementation name ('lnd', 'cln', 'eclair', 'ldk') for a pod."""
    app_name = (pod.metadata.labels or {}).get("app.kubernetes.io/name", "")
    for impl in LN_IMPLS:
        if impl in app_name:
            return impl
    container_names = {c.name for c in (pod.spec.containers or [])}
    for impl in LN_IMPLS:
        if impl in container_names:
            return impl
    return "lnd"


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
    impl = detect_ln_impl(pod)
    clients = {
        "lnd": ["lncli", "--network", chain],
        "cln": ["lightning-cli", "--network", chain],
        "eclair": ["eclair-cli", "-p", ECLAIR_API_PASSWORD],
        "ldk": ["ldk-server-cli"],
    }
    extra = params.split() if isinstance(params, str) else [str(p) for p in params]
    cmd = ["kubectl", "-n", namespace, "exec", pod_name, "--", *clients[impl], method, *extra]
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
    impl = detect_ln_impl(pod)
    if impl == "ldk":
        return json.loads(_rpc(pod_name, "get-node-info"))["node_id"]
    info = json.loads(_rpc(pod_name, "getinfo"))
    pubkey_keys = {"lnd": "identity_pubkey", "cln": "id", "eclair": "nodeId"}
    return info[pubkey_keys[impl]]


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
    impl = detect_ln_impl(pod)
    if impl in ("ldk", "eclair"):
        # Reachable by service name
        return f"{pod.metadata.name}.{pod.metadata.namespace}"
    info = json.loads(_rpc(pod_name, "getinfo"))
    if impl == "cln":
        return info["alias"]
    uris = info["uris"]
    return uris[0].split("@")[1] if uris else ""
