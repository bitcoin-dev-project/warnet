import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass
from enum import Enum, auto
from pathlib import Path
from typing import Callable, Optional

import click
from rich.prompt import Prompt

from .constants import (
    HELM_BINARY_NAME,
    HELM_BLESSED_NAME_AND_CHECKSUMS,
    HELM_BLESSED_VERSION,
    HELM_DOWNLOAD_URL_STUB,
    KUBECTL_BINARY_NAME,
    KUBECTL_BLESSED_NAME_AND_CHECKSUMS,
    KUBECTL_BLESSED_VERSION,
    KUBECTL_DOWNLOAD_URL_STUB,
)
from .graph import inquirer_create_network
from .network import copy_network_defaults, copy_plugins_defaults, copy_scenario_defaults


class ToolStatus(Enum):
    Satisfied = auto()
    Unsatisfied = auto()


@dataclass(slots=True)
class ToolInfo:
    tool_name: str
    is_installed_func: Callable[[], tuple[bool, str]]
    install_instruction: str
    install_url: str


def _check_binary(binary: str, version_args: list[str]) -> tuple[bool, str]:
    location = shutil.which(binary)
    if not location:
        return False, ""
    try:
        result = subprocess.run([binary, *version_args], capture_output=True, text=True)
    except FileNotFoundError as err:
        return False, str(err)
    if result.returncode == 0:
        return True, location
    return False, ""


def _is_minikube_installed() -> tuple[bool, str]:
    return _check_binary("minikube", ["version", "--short"])


def _is_minikube_running() -> tuple[bool, str]:
    try:
        result = subprocess.run(["minikube", "status"], capture_output=True, text=True)
    except FileNotFoundError:
        return False, ""
    if result.returncode == 0 and "Running" in result.stdout:
        return True, "minikube is running"
    return False, ""


def _is_minikube_version_valid_on_darwin() -> tuple[bool, str]:
    location = shutil.which("minikube")
    if not location:
        return False, ""
    try:
        result = subprocess.run(["minikube", "version", "--short"], capture_output=True, text=True)
    except FileNotFoundError as err:
        return False, str(err)
    if result.returncode != 0:
        return False, ""
    version = result.stdout.strip().split()[-1]
    return version not in ("v1.32.0", "1.33.0"), f"{location} ({version})"


def _is_docker_installed() -> tuple[bool, str]:
    return _check_binary("docker", ["--version"])


def _is_docker_running() -> tuple[bool, str]:
    try:
        result = subprocess.run(["docker", "info"], capture_output=True, text=True)
    except FileNotFoundError:
        return False, ""
    if result.returncode == 0:
        return True, "docker is running"
    return False, ""


def _is_docker_desktop_running() -> tuple[bool, str]:
    location = shutil.which("docker")
    if not location:
        return False, ""
    try:
        result = subprocess.run(["docker", "info"], capture_output=True, text=True)
    except FileNotFoundError as err:
        return False, str(err)
    if result.returncode == 0:
        return "Docker Desktop" in result.stdout, location
    return False, ""


def _is_docker_desktop_kube_running() -> tuple[bool, str]:
    try:
        cluster_info = subprocess.run(
            ["kubectl", "cluster-info", "--request-timeout=1"],
            capture_output=True,
            text=True,
        )
    except Exception:
        print()
        return False, "Please enable kubernetes in Docker Desktop"
    if cluster_info.returncode == 0:
        indented_output = cluster_info.stdout.strip().replace("\n", "\n\t")
        return True, f"\n\t{indented_output}"
    return False, ""


def _check_or_offer_install(
    binary: str,
    display_name: str,
    version_args: list[str],
    installer: Callable[[], None],
) -> tuple[bool, str]:
    ok, location = _check_binary(binary, version_args)
    if ok:
        return True, location
    if shutil.which(binary):
        return False, ""
    print()
    try:
        install = click.confirm(
            click.style(
                f"Would you like Warnet to install {display_name} into your virtual environment?",
                fg="blue",
                bold=True,
            ),
            default=True,
        )
    except click.Abort:
        msg = "Setup cancelled by user."
        click.secho(msg, fg="yellow")
        return False, msg
    if install:
        click.secho(f"    Installing {display_name}...", fg="yellow", bold=True)
        installer()
        return _check_binary(binary, version_args)
    return False, f"Please install {display_name}."


def _check_installation(tool_info: ToolInfo) -> ToolStatus:
    has_good_version, location = tool_info.is_installed_func()
    if not has_good_version:
        instruction_label = click.style("    Instruction: ", fg="yellow", bold=True)
        instruction_text = click.style(tool_info.install_instruction, fg="yellow")
        url_label = click.style("    URL: ", fg="yellow", bold=True)
        url_text = click.style(tool_info.install_url, fg="yellow")

        click.secho(f" 💥 {tool_info.tool_name} is not satisfied. {location}", fg="yellow")
        click.echo(instruction_label + instruction_text)
        click.echo(url_label + url_text)
        return ToolStatus.Unsatisfied
    click.secho(f" ⭐️ {tool_info.tool_name} is satisfied: {location}", bold=False)
    return ToolStatus.Satisfied


SETUP_TOOLS = {
    "docker": ToolInfo(
        tool_name="Docker",
        is_installed_func=_is_docker_installed,
        install_instruction="Install Docker from Docker's official site.",
        install_url="https://docs.docker.com/engine/install/",
    ),
    "docker_desktop": ToolInfo(
        tool_name="Docker Desktop",
        is_installed_func=_is_docker_desktop_running,
        install_instruction="Make sure Docker Desktop is installed and running.",
        install_url="https://docs.docker.com/desktop/",
    ),
    "docker_running": ToolInfo(
        tool_name="Running Docker",
        is_installed_func=_is_docker_running,
        install_instruction="Please make sure docker is running",
        install_url="https://docs.docker.com/engine/install/",
    ),
    "docker_desktop_kube": ToolInfo(
        tool_name="Kubernetes Running in Docker Desktop",
        is_installed_func=_is_docker_desktop_kube_running,
        install_instruction="Please enable the local kubernetes cluster in Docker Desktop",
        install_url="https://docs.docker.com/desktop/kubernetes/",
    ),
    "minikube": ToolInfo(
        tool_name="Minikube",
        is_installed_func=_is_minikube_installed,
        install_instruction="Install Minikube from the official Minikube site.",
        install_url="https://minikube.sigs.k8s.io/docs/start/",
    ),
    "minikube_version": ToolInfo(
        tool_name="Minikube's version",
        is_installed_func=_is_minikube_version_valid_on_darwin,
        install_instruction="Install the latest Minikube from the official Minikube site.",
        install_url="https://minikube.sigs.k8s.io/docs/start/",
    ),
    "minikube_running": ToolInfo(
        tool_name="Running Minikube",
        is_installed_func=_is_minikube_running,
        install_instruction="Please make sure minikube is running",
        install_url="https://minikube.sigs.k8s.io/docs/start/",
    ),
    "kubectl": ToolInfo(
        tool_name="Kubectl",
        is_installed_func=lambda: _check_or_offer_install(
            "kubectl", "Kubectl", ["version", "--client"], install_kubectl_rootlessly_to_venv
        ),
        install_instruction="Install kubectl.",
        install_url="https://kubernetes.io/docs/tasks/tools/install-kubectl/",
    ),
    "helm": ToolInfo(
        tool_name="Helm",
        is_installed_func=lambda: _check_or_offer_install(
            "helm", "Helm", ["version"], install_helm_rootlessly_to_venv
        ),
        install_instruction="Install Helm from Helm's official site, or rootlessly install Helm using Warnet's downloader when prompted.",
        install_url="https://helm.sh/docs/intro/install/",
    ),
}


@click.command()
def setup():
    """Setup warnet"""
    print("                                                                    ")
    print("                    ╭───────────────────────────╮                   ")
    print("                    │  Welcome to Warnet Setup  │                   ")
    print("                    ╰───────────────────────────╯                   ")
    print("                                                                    ")
    print("    Let's find out if your system has what it takes to run Warnet...")
    print("")

    try:
        platforms = [
            "Minikube",
            "Docker Desktop",
            "No Backend (Interacting with remote cluster, see `warnet auth --help`)",
        ]
        click.secho("Which platform would you like to use?", fg="blue", bold=True)
        for idx, label in enumerate(platforms, 1):
            click.echo(f"  {idx}. {label}")
        try:
            choice = Prompt.ask(
                "Select a platform",
                choices=[str(i) for i in range(1, len(platforms) + 1)],
                default="1",
            )
        except (KeyboardInterrupt, EOFError):
            click.secho("Please re-run setup.", fg="yellow")
            sys.exit(1)

        selected_platform = platforms[int(choice) - 1]
        checks = ["kubectl", "helm"]
        if selected_platform == "Docker Desktop":
            checks.extend(["docker", "docker_desktop", "docker_running", "docker_desktop_kube"])
        elif selected_platform == "Minikube":
            checks.extend(["docker", "docker_running", "minikube"])
            if platform.system() == "Darwin":
                checks.append("minikube_version")
            checks.append("minikube_running")

        check_results = [_check_installation(SETUP_TOOLS[key]) for key in checks]
        if ToolStatus.Unsatisfied in check_results:
            click.secho(
                "Please fix the installation issues above and try setup again.", fg="yellow"
            )
            sys.exit(1)
        click.secho(" ⭐️ Warnet prerequisites look good.\n")

    except Exception as e:
        click.echo(f"{e}\n\n")
        click.secho(f"An error occurred while running the quick start script:\n\n{e}\n\n", fg="red")
        click.secho(
            "Please report the above context to https://github.com/bitcoin-dev-project/warnet/issues",
            fg="yellow",
        )
        return False


def create_warnet_project(directory: Path, check_empty: bool = False):
    """Common function to create a warnet project"""
    if check_empty and any(directory.iterdir()):
        click.secho(f"Warning: Directory {directory} is not empty", fg="yellow")
        if not click.confirm("Do you want to continue?", default=True):
            return

    try:
        copy_network_defaults(directory)
        copy_scenario_defaults(directory)
        copy_plugins_defaults(directory)
        click.echo(f"Created warnet project structure in {directory}")
    except Exception as e:
        click.secho(f"Error creating project: {e}", fg="red")
        raise e


@click.command()
@click.argument(
    "directory", type=click.Path(file_okay=False, dir_okay=True, resolve_path=True, path_type=Path)
)
def new(directory: Path):
    """Create a new warnet project in the specified directory"""
    new_internal(directory)


def new_internal(directory: Path, from_init=False):
    if directory.exists() and not from_init:
        click.secho(f"Error: Directory {directory} already exists", fg="red")
        return

    click.secho("\nCreating project structure...", fg="yellow", bold=True)
    project_path = Path(os.path.expanduser(directory))
    create_warnet_project(project_path)

    click.secho("\nGenerating custom network...", fg="yellow", bold=True)
    custom_network_path = inquirer_create_network(directory)

    if custom_network_path:
        click.echo(
            f"\nEdit the network files found under {custom_network_path}/ before deployment if you want to customise the network."
        )
        click.echo("\nWhen you're ready, run the following command to deploy this network:")
        click.echo(f"  warnet deploy {custom_network_path}")


@click.command()
def init():
    """Initialize a warnet project in the current directory"""
    current_dir = Path.cwd()
    new_internal(directory=current_dir, from_init=True)


def get_os_name_for_helm() -> Optional[str]:
    """Return a short operating system name suitable for downloading a helm binary."""
    uname_sys = platform.system().lower()
    if "linux" in uname_sys:
        return "linux"
    if uname_sys == "darwin":
        return "darwin"
    if "win" in uname_sys:
        return "windows"
    return None


def is_in_virtualenv() -> bool:
    """Check if the user is in a virtual environment."""
    return hasattr(sys, "real_prefix") or (
        hasattr(sys, "base_prefix") and sys.base_prefix != sys.prefix
    )


def download_file(url, destination):
    click.secho(f"    Downloading {url}", fg="blue")
    try:
        with urllib.request.urlopen(url) as response, open(destination, "wb") as f:
            shutil.copyfileobj(response, f)
    except urllib.error.HTTPError as e:
        raise Exception(f"Failed to download {url} (status code {e.code})") from e


def query_arch_from_uname(arch: str) -> Optional[str]:
    if arch.startswith("armv5"):
        return "armv5"
    if arch.startswith("armv6"):
        return "armv6"
    if arch.startswith("armv7"):
        return "arm"
    if arch in ("aarch64", "arm64"):
        return "arm64"
    if arch in ("x86", "i686", "i386"):
        return "386"
    if arch == "x86_64":
        return "amd64"
    return None


def verify_sha256(file_path, expected_checksum: str) -> None:
    click.secho("    Verifying checksum...", fg="blue")
    sha256_hash = hashlib.sha256()
    with open(file_path, "rb") as f:
        for byte_block in iter(lambda: f.read(65536), b""):
            sha256_hash.update(byte_block)
    if sha256_hash.hexdigest() != expected_checksum.strip():
        raise Exception("Checksum verification failed!")
    click.secho("    Checksum verified.", fg="blue")


def install_to_venv(bin_path, binary_name):
    venv_bin_dir = os.path.join(sys.prefix, "bin")
    dst_path = os.path.join(venv_bin_dir, binary_name)
    shutil.move(bin_path, dst_path)
    os.chmod(dst_path, 0o755)
    click.secho(f"    {binary_name} installed into {dst_path}", fg="blue")


def _prepare_venv_target(tool_label: str) -> tuple[str, str]:
    if not is_in_virtualenv():
        click.secho(
            "Error: You are not in a virtual environment. Please activate a virtual environment and try again.",
            fg="yellow",
        )
        sys.exit(1)

    os_name = get_os_name_for_helm()
    if os_name is None:
        click.secho(
            "Error: Could not determine the operating system of this computer.", fg="yellow"
        )
        sys.exit(1)

    uname_arch = platform.machine()
    arch = query_arch_from_uname(uname_arch)
    if not arch:
        click.secho(f"No {tool_label} binary candidate for arch: {uname_arch}", fg="red")
        sys.exit(1)
    return os_name, arch


def install_helm_rootlessly_to_venv():
    os_name, arch = _prepare_venv_target("Helm")
    version = HELM_BLESSED_VERSION
    helm_filename = f"{HELM_BINARY_NAME}-{version}-{os_name}-{arch}.tar.gz"
    checksum = next(
        (b["checksum"] for b in HELM_BLESSED_NAME_AND_CHECKSUMS if b["name"] == helm_filename),
        None,
    )
    if not checksum:
        click.secho("Could not find a matching helm binary and checksum", fg="red")
        sys.exit(1)

    helm_url = f"{HELM_DOWNLOAD_URL_STUB}{helm_filename}"
    try:
        with tempfile.TemporaryDirectory() as temp_dir:
            helm_archive_path = os.path.join(temp_dir, helm_filename)
            download_file(helm_url, helm_archive_path)
            verify_sha256(helm_archive_path, checksum)

            with tarfile.open(helm_archive_path, "r:gz") as tar:
                tar.extractall(path=temp_dir)
            helm_bin_path = os.path.join(temp_dir, f"{os_name}-{arch}", HELM_BINARY_NAME)
            install_to_venv(helm_bin_path, HELM_BINARY_NAME)

            click.secho(
                f"    {HELM_BINARY_NAME} {version} installed successfully to your virtual environment!\n",
                fg="blue",
            )
    except Exception as e:
        click.secho(f"Error: {e}\nCould not install helm.", fg="yellow")
        sys.exit(1)


def install_kubectl_rootlessly_to_venv():
    os_name, arch = _prepare_venv_target("Kubectl")
    checksum = next(
        (
            b["checksum"]
            for b in KUBECTL_BLESSED_NAME_AND_CHECKSUMS
            if b["system"] == os_name and b["arch"] == arch
        ),
        None,
    )
    if not checksum:
        click.secho(
            f"Could not find a matching kubectl binary and checksum for {os_name}/{arch}",
            fg="red",
        )
        sys.exit(1)

    kubectl_url = f"{KUBECTL_DOWNLOAD_URL_STUB}/{os_name}/{arch}/{KUBECTL_BINARY_NAME}"
    try:
        with tempfile.TemporaryDirectory() as temp_dir:
            binary_path = os.path.join(temp_dir, KUBECTL_BINARY_NAME)
            download_file(kubectl_url, binary_path)
            verify_sha256(binary_path, checksum)
            install_to_venv(binary_path, KUBECTL_BINARY_NAME)

            click.secho(
                f"    {KUBECTL_BINARY_NAME} {KUBECTL_BLESSED_VERSION} installed successfully to your virtual environment!\n",
                fg="blue",
            )
    except Exception as e:
        click.secho(f"Error: {e}\nCould not install kubectl.", fg="yellow")
        sys.exit(1)
