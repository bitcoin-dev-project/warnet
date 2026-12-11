import subprocess
import urllib.error
import urllib.request
from importlib.resources import files

ARCHES = ["amd64", "arm64"]

CMAKE_BUILD_ARGS = (
    "-DBUILD_TESTS=OFF -DBUILD_GUI=OFF -DBUILD_BENCH=OFF"
    " -DBUILD_UTIL=ON -DBUILD_FUZZ_BINARY=OFF -DWITH_ZMQ=ON"
)
AUTOTOOLS_BUILD_ARGS = (
    "--disable-tests --without-gui --disable-bench"
    " --disable-fuzz-binary --enable-suppress-external-warnings"
    " --with-incompatible-bdb"
)

dockerfile_cmake = files("resources.images.bitcoin").joinpath("Dockerfile.cmake")
dockerfile_autotools = files("resources.images.bitcoin").joinpath("Dockerfile.autotools")


def detect_build_system(repo: str, commit_sha: str) -> str:
    """Detect whether a Bitcoin Core ref uses CMake or autotools.

    Probes the GitHub raw content URL for CMakeLists.txt at the given ref
    (branch, tag, or commit SHA). A 200 means cmake, a 404 means autotools.
    Any other error is logged and falls back to cmake so we don't silently
    pick the wrong build system when the probe itself misbehaves.
    """
    url = f"https://raw.githubusercontent.com/{repo}/{commit_sha}/CMakeLists.txt"
    print(f"Detecting build system: GET {url}")
    try:
        with urllib.request.urlopen(url, timeout=15) as resp:
            print(f"  HTTP {resp.status} -> cmake")
            return "cmake"
    except urllib.error.HTTPError as e:
        if e.code == 404:
            api_url = (
                f"https://api.github.com/repos/{repo}/contents/CMakeLists.txt?ref={commit_sha}"
            )
            req = urllib.request.Request(api_url, headers={"User-Agent": "warnet-image-build"})
            try:
                with urllib.request.urlopen(req, timeout=15) as api_resp:
                    print(f"  HTTP {api_resp.status} -> cmake")
                    return "cmake"
            except urllib.error.HTTPError as api_error:
                body = api_error.read().decode()
                if api_error.code == 404:
                    if "No commit found for the ref" in body:
                        raise ValueError(f"Ref not found in {repo}: {commit_sha}") from api_error
                    print("  HTTP 404 -> autotools")
                    return "autotools"
                raise RuntimeError(
                    f"GitHub API error {api_error.code} {api_error.reason} while probing {api_url}"
                ) from api_error
            except urllib.error.URLError as api_error:
                raise RuntimeError(
                    f"Could not reach GitHub API to verify build system: {api_error}"
                ) from api_error
        raise RuntimeError(f"GitHub returned HTTP {e.code} {e.reason} while probing {url}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"Could not reach GitHub to detect build system: {e}") from e


def _run_docker(args: list[str]) -> bool:
    try:
        subprocess.run(args, check=True)
        return True
    except subprocess.CalledProcessError:
        return False


def build_image(
    repo: str,
    commit_sha: str,
    tags: str,
    build_args: str,
    arches: str,
    action: str,
    no_patches: bool = False,
):
    try:
        build_system = detect_build_system(repo, commit_sha)
    except (ValueError, RuntimeError) as e:
        print(f"Error: {e}")
        return False
    print(f"Detected build system: {build_system}")

    if build_system == "cmake":
        dockerfile_path = dockerfile_cmake
        default_build_args = CMAKE_BUILD_ARGS
    else:
        dockerfile_path = dockerfile_autotools
        default_build_args = AUTOTOOLS_BUILD_ARGS

    build_args = build_args or default_build_args

    build_arches = ARCHES if not arches else [a.strip() for a in arches.split(",") if a.strip()]

    print(f"{repo=:}")
    print(f"{commit_sha=:}")
    print(f"{tags=:}")
    print(f"{build_args=:}")
    print(f"{build_arches=:}")
    print(f"Using Dockerfile: {dockerfile_path}")

    builder_name = "bitcoind-builder"
    create_builder_cmd = ["docker", "buildx", "create", "--name", builder_name, "--use"]
    use_builder_cmd = ["docker", "buildx", "use", "--builder", builder_name]
    cleanup_builder_cmd = ["docker", "buildx", "rm", builder_name]

    if not _run_docker(create_builder_cmd) and not _run_docker(use_builder_cmd):
        print(f"Could not create or use builder {builder_name} and create new builder")
        return False

    tag_args = [arg for tag in tags.split(",") for arg in ("--tag", tag.strip())]
    print(f"{tag_args=}")

    platforms = ",".join(f"linux/{arch}" for arch in build_arches)

    build_command = [
        "docker",
        "buildx",
        "build",
        "--platform",
        platforms,
        "--build-arg",
        f"REPO={repo}",
        "--build-arg",
        f"COMMIT_SHA={commit_sha}",
        "--build-arg",
        f"BUILD_ARGS={build_args}",
        "--build-arg",
        f"NO_PATCHES={'true' if no_patches else 'false'}",
        *tag_args,
        "--file",
        str(dockerfile_path),
        str(dockerfile_path.parent),
        f"--{action}",
    ]
    print(f"Using {build_command=}")

    res = False
    try:
        res = _run_docker(build_command)
    except Exception as e:
        print(f"Error:\n{e}")
    finally:
        if not _run_docker(cleanup_builder_cmd):
            print("Warning: Failed to remove the buildx builder.")
        else:
            print("Buildx builder removed successfully.")

    return bool(res)
