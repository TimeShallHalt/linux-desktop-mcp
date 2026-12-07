import os
import selectors
import shutil
import signal
import subprocess
import time
from contextlib import suppress


OUTPUT_LIMIT = 65536


def read_pipe(fd: int, output: bytearray, count: int) -> bytes:
    data = os.read(fd, count)
    remaining = OUTPUT_LIMIT + 1 - len(output)
    output.extend(data[:remaining])
    return data


def run(command: str, sudo: bool, cwd: str | None, timeout: int) -> dict:
    shell = shutil.which("bash") or "/bin/sh"
    args = [shell, "-c", command]
    if sudo:
        args = ["sudo", "-n", "--", *args]

    try:
        process = subprocess.Popen(
            args,
            cwd=os.path.expanduser(cwd) if cwd is not None else None,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
    except (OSError, ValueError) as exc:
        return {
            "exit_code": 126, "stdout": "", "stderr": str(exc),
            "timed_out": False, "truncated": False,
        }

    stdout = bytearray()
    stderr = bytearray()
    deadline = time.monotonic() + timeout
    with process, selectors.DefaultSelector() as selector:
        for pipe, output in ((process.stdout, stdout), (process.stderr, stderr)):
            os.set_blocking(pipe.fileno(), False)
            selector.register(pipe, selectors.EVENT_READ, output)

        while process.poll() is None and (remaining := deadline - time.monotonic()) > 0:
            for key, _ in selector.select(min(remaining, 0.05)):
                if not read_pipe(key.fd, key.data, OUTPUT_LIMIT):
                    selector.unregister(key.fileobj)

        timed_out = process.poll() is None
        if timed_out:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()

        # Collect buffered output without waiting on background jobs that kept a pipe open.
        for key in selector.get_map().values():
            with suppress(BlockingIOError):
                while (remaining := OUTPUT_LIMIT + 1 - len(key.data)) > 0:
                    if not read_pipe(key.fd, key.data, remaining):
                        break

    return {
        "exit_code": process.returncode,
        "stdout": stdout[:OUTPUT_LIMIT].decode("utf-8", errors="replace"),
        "stderr": stderr[:OUTPUT_LIMIT].decode("utf-8", errors="replace"),
        "timed_out": timed_out,
        "truncated": len(stdout) > OUTPUT_LIMIT or len(stderr) > OUTPUT_LIMIT,
    }
