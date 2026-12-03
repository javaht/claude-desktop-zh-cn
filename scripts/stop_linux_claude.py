#!/usr/bin/env python3
"""Request shutdown of the selected Claude Desktop installation on Linux."""
from __future__ import annotations

import errno
import os
from pathlib import Path
import re
import signal
import sys
import time


PROC = Path("/proc")
HELPER_TYPE = re.compile(rb"(?:^|[\0\s])--type(?:[=\0\s]|$)")
WAIT_SECONDS = 15


def desktop_processes(executable: Path) -> dict[int, bool]:
    """Map Electron PIDs to whether they are verified main processes."""
    return {
        int(entry.name): is_main
        for entry in PROC.iterdir()
        if entry.name.isdecimal() and (is_main := desktop_process(entry, executable)) is not None
    }


def desktop_process(entry: Path, executable: Path) -> bool | None:
    try:
        resolved = (entry / "exe").readlink()
    except PermissionError:
        # The command line may still tell us to wait, but cannot authorize a signal.
        resolved = None
    except OSError:
        return None
    if resolved not in (None, executable, executable.with_name(executable.name + " (deleted)")):
        return None
    try:
        command = (entry / "cmdline").read_bytes()
    except OSError:
        return None
    if not command:
        return None
    if resolved is None:
        target = os.fsencode(executable)
        first_arg = command.partition(b"\0")[0]
        if first_arg == target or first_arg.startswith(target + b" "):
            return False
        return None
    arguments = command.rstrip(b"\0").split(b"\0")
    if len(arguments) > 1:
        return not any(arg == b"--type" or arg.startswith(b"--type=") for arg in arguments[1:])
    # Electron can replace argv with a single process title containing its flags.
    return HELPER_TYPE.search(arguments[0]) is None


def request_shutdown(pid: int, executable: Path) -> None:
    entry = PROC / str(pid)
    if hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"):
        try:
            # Open the pidfd before confirming the target. If the PID is reused
            # after the check, the signal still refers to the original process.
            with os.fdopen(os.pidfd_open(pid), "rb") as process:
                if desktop_process(entry, executable):
                    signal.pidfd_send_signal(process.fileno(), signal.SIGTERM)
            return
        except OSError as error:
            if error.errno != errno.ENOSYS:
                raise
    if desktop_process(entry, executable):
        os.kill(pid, signal.SIGTERM)


def stop_claude(executable: Path) -> bool:
    processes = desktop_processes(executable)
    if not processes:
        return True
    print("Claude Desktop 正在运行，等待完全退出…", flush=True)
    for pid, is_main in processes.items():
        if not is_main:
            continue
        try:
            request_shutdown(pid, executable)
        except (ProcessLookupError, PermissionError):
            continue

    deadline = time.monotonic() + WAIT_SECONDS
    while desktop_processes(executable):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(1, remaining))
    return True


if __name__ == "__main__":
    app_dir = Path(sys.argv[1]).resolve()
    raise SystemExit(0 if stop_claude(app_dir / "claude-desktop") else 1)
