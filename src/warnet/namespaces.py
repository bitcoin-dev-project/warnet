import shutil
from pathlib import Path

import click

from .constants import (
    DEFAULT_NAMESPACES,
    DEFAULTS_NAMESPACE_FILE,
    NAMESPACES_DIR,
    NAMESPACES_FILE,
    WARGAMES_NAMESPACE_PREFIX,
)
from .k8s import delete_namespace, get_namespaces_by_type


def copy_namespaces_defaults(directory: Path):
    """Create the project structure for a warnet project"""
    (directory / NAMESPACES_DIR.name / DEFAULT_NAMESPACES).mkdir(parents=True, exist_ok=True)
    target_namespaces_defaults = (
        directory / NAMESPACES_DIR.name / DEFAULT_NAMESPACES / DEFAULTS_NAMESPACE_FILE
    )
    target_namespaces_example = (
        directory / NAMESPACES_DIR.name / DEFAULT_NAMESPACES / NAMESPACES_FILE
    )
    shutil.copy2(
        NAMESPACES_DIR / DEFAULT_NAMESPACES / DEFAULTS_NAMESPACE_FILE, target_namespaces_defaults
    )
    shutil.copy2(NAMESPACES_DIR / DEFAULT_NAMESPACES / NAMESPACES_FILE, target_namespaces_example)


@click.group(name="namespaces")
def namespaces():
    """Namespaces commands"""


@namespaces.command()
def list():
    """List all active namespaces with the 'wargames-' prefix"""
    warnet_namespaces = [
        ns.metadata.name for ns in get_namespaces_by_type(WARGAMES_NAMESPACE_PREFIX)
    ]

    if warnet_namespaces:
        print("Warnet namespaces:")
        for ns in warnet_namespaces:
            print(f"- {ns}")
    else:
        print("No warnet namespaces found.")


@namespaces.command()
@click.option("--all", "destroy_all", is_flag=True, help="Destroy all warnet- prefixed namespaces")
@click.argument("namespace", required=False)
def destroy(destroy_all: bool, namespace: str):
    """Destroy a specific namespace or all 'wargames-' prefixed namespaces.

    Only namespaces with the 'wargames-' prefix can be destroyed this way.
    """
    if destroy_all:
        targets = [ns.metadata.name for ns in get_namespaces_by_type(WARGAMES_NAMESPACE_PREFIX)]
        if not targets:
            print("No warnet namespaces found to destroy.")
            return
    elif namespace:
        if not namespace.startswith(WARGAMES_NAMESPACE_PREFIX):
            print(f"Error: Can only destroy namespaces with '{WARGAMES_NAMESPACE_PREFIX}' prefix")
            return
        targets = [namespace]
    else:
        print("Error: Please specify a namespace or use --all flag.")
        return

    for ns in targets:
        try:
            delete_namespace(ns)
            print(f"Destroyed namespace: {ns}")
        except Exception as e:
            print(f"Failed to destroy namespace {ns}: {e}")
