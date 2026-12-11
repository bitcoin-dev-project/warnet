import subprocess
from collections.abc import Sequence

Command = str | Sequence[str]


def _prepare_argv(command: Command) -> tuple[Command, bool]:
    if isinstance(command, str):
        return command, True
    return [str(part) for part in command], False


def run_command(command: Command) -> str:
    argv, use_shell = _prepare_argv(command)
    kwargs = {"shell": True, "executable": "bash"} if use_shell else {"shell": False}
    result = subprocess.run(argv, capture_output=True, text=True, **kwargs)
    if result.returncode != 0:
        raise Exception(result.stderr)
    return result.stdout


def run_command_bytes(command: Sequence[str]) -> bytes:
    result = subprocess.run([str(part) for part in command], capture_output=True)
    if result.returncode != 0:
        raise Exception(result.stderr.decode("utf-8", errors="replace"))
    return result.stdout


def stream_command(command: Command) -> bool:
    popen_args = ["bash", "-c", command] if isinstance(command, str) else [str(p) for p in command]
    process = subprocess.Popen(
        popen_args,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )

    message = ""
    assert process.stdout is not None
    for line in iter(process.stdout.readline, ""):
        message += line
        print(line, end="")

    process.stdout.close()
    return_code = process.wait()

    if return_code != 0:
        raise Exception(message)
    return True
