#!/usr/bin/env python3
"""Run a command under landstrip with a base policy and a deny-only monitor."""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import IO, Any

USAGE = (
    "usage: sandbox-run [--rw DIR] [--ro DIR] [--sandbox-policy FILE]"
    " [--sandbox-profile NAME] [--sandbox-log FILE] [--containers] [--no-sandbox] -- CMD [ARGS...]\n"
    "       sandbox-run --wrap SHIM_PATH [runner flags and agent args]"
)
VALUE_FLAGS = {
    "--rw": "rw",
    "--ro": "ro",
    "--sandbox-policy": "policies",
    "--sandbox-profile": "profiles",
    "--sandbox-log": "log",
    "--wrap": "wrap",
}
INSTALL_HINT = (
    "sandbox-run: landstrip not found on PATH or in ~/.local/bin."
    " Install it from https://github.com/smb374/sandbox-run (install.sh)."
)

PROXY_WAIT_SECONDS = 5


class UsageError(Exception):
    pass


class RunnerError(Exception):
    pass


@dataclass
class Options:
    rw: list[str] = field(default_factory=list)
    ro: list[str] = field(default_factory=list)
    policies: list[str] = field(default_factory=list)
    profiles: list[str] = field(default_factory=list)
    log: str | None = None
    containers: bool = False
    no_sandbox: bool = False
    wrap: str | None = None
    cmd: list[str] = field(default_factory=list)


def is_wrapper_mode(argv: list[str]) -> bool:
    for arg in argv:
        if arg == "--":
            return False
        if arg == "--wrap" or arg.startswith("--wrap="):
            return True
    return False


def parse_args(argv: list[str]) -> Options:
    opts = Options()
    wrapper = is_wrapper_mode(argv)
    i = 0
    while i < len(argv):
        arg = argv[i]
        i += 1
        if arg == "--":
            opts.cmd.extend(argv[i:])
            break
        if arg == "--no-sandbox":
            opts.no_sandbox = True
            continue
        if arg == "--containers":
            opts.containers = True
            continue
        flag, eq, value = arg.partition("=")
        if flag not in VALUE_FLAGS:
            if wrapper:
                opts.cmd.append(arg)
                continue
            raise UsageError(f"unexpected argument: {arg}")
        if not eq:
            if i >= len(argv):
                raise UsageError(f"missing value for {flag}")
            value = argv[i]
            i += 1
        attr = VALUE_FLAGS[flag]
        if attr in ("log", "wrap"):
            setattr(opts, attr, value)
            continue
        if attr == "profiles" and (
            not value or value in (".", "..") or "/" in value or os.sep in value
        ):
            raise UsageError(f"invalid profile name: {value!r}")
        getattr(opts, attr).append(value)
    if not opts.cmd and not wrapper:
        raise UsageError("missing command after --")
    return opts


def find_real_binary(shim: str, env: dict[str, str] | os._Environ[str]) -> str | None:
    name = os.path.basename(shim)
    shim_real = os.path.realpath(shim)
    for d in env.get("PATH", "").split(os.pathsep):
        candidate = os.path.join(d or ".", name)
        if (
            os.path.isfile(candidate)
            and os.access(candidate, os.X_OK)
            and os.path.realpath(candidate) != shim_real
        ):
            return candidate
    return None


def find_landstrip() -> str | None:
    found = shutil.which("landstrip")
    if found:
        return found
    fallback = os.path.expanduser("~/.local/bin/landstrip")
    return fallback if os.access(fallback, os.X_OK) else None


def policy_files(opts: Options, env: dict[str, str] | os._Environ[str]) -> list[str]:
    config_home = env.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    config_dir = os.path.join(config_home, "landstrip")
    names = ["base", *opts.profiles]
    files = [os.path.join(config_dir, f"{n}.json") for n in names]
    local = os.path.join(config_dir, "local.json")
    if os.path.exists(local):
        files.append(local)
    files.extend(opts.policies)
    for f in files:
        if not os.path.isfile(f):
            raise RunnerError(f"policy file not found: {f}")
    return files


def resolve_supervisor_sockets(landstrip: str, files: list[str]) -> list[str]:
    cmd = [landstrip, "resolve"]
    for f in files:
        cmd += ["-p", f]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RunnerError(f"landstrip resolve failed: {proc.stderr.strip()}")
    try:
        sockets = json.loads(proc.stdout.rstrip("\0"))["parameters"]["policy"].get(
            "supervisorSockets", []
        )
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise RunnerError(f"unexpected landstrip resolve output: {e!r}") from e
    return list(sockets)


def container_sockets(env: dict[str, str]) -> list[str]:
    runtime = env.get("XDG_RUNTIME_DIR")
    podman = [os.path.join(runtime, "podman", "podman.sock")] if runtime else []
    return [*podman, "/run/podman", "/run/docker.sock", "/var/run/docker.sock"]


def build_overlay(
    opts: Options, supervisor_sockets: list[str], cwd: str
) -> dict[str, Any]:
    def absolute(p: str) -> str:
        return p if p.startswith("~") else os.path.join(cwd, p)

    return {
        "filesystem": {
            "allowWrite": [absolute(p) for p in opts.rw],
            "allowRead": [absolute(p) for p in opts.ro],
        },
        "network": {"supervisorSockets": supervisor_sockets},
    }


def handle_frame(raw: bytes, log: IO[str] | None, stderr: IO[str]) -> bytes | None:
    """Handle one monitor message. Return the reply frame for an Ask, else None."""
    try:
        msg = json.loads(raw)
    except ValueError:
        return None
    method = msg.get("method", "")
    params = msg.get("parameters") or {}
    if method.endswith(".Ask"):
        reply = {"parameters": {"id": params.get("id"), "verdict": "deny"}}
        return json.dumps(reply, separators=(",", ":")).encode() + b"\0"
    if method.endswith(".Fail"):
        print(
            f"landstrip: {params.get('error', 'sandbox failed')}",
            file=stderr,
            flush=True,
        )
    elif log is not None:
        log.write(raw.decode(errors="replace") + "\n")
        log.flush()
    return None


def monitor(sock: socket.socket, log_path: str | None, stderr: IO[str]) -> None:
    log = open(os.path.expanduser(log_path), "a") if log_path else None
    buf = b""
    try:
        while True:
            try:
                chunk = sock.recv(65536)
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
            *frames, buf = buf.split(b"\0")
            for frame in frames:
                reply = handle_frame(frame, log, stderr)
                if reply is not None:
                    try:
                        sock.sendall(reply)
                    except OSError:
                        return
    finally:
        sock.close()
        if log is not None:
            log.close()


def exit_code(returncode: int) -> int:
    return 128 - returncode if returncode < 0 else returncode


def bus_upstream(env: dict[str, str]) -> str | None:
    addr = env.get("DBUS_SESSION_BUS_ADDRESS")
    if addr:
        return addr
    path = os.path.join(env.get("XDG_RUNTIME_DIR", ""), "bus")
    if env.get("XDG_RUNTIME_DIR") and os.path.exists(path):
        return f"unix:path={path}"
    return None


@contextmanager
def bus_proxy(env: dict[str, str], tmp: str) -> Iterator[str | None]:
    """Yield the child's session bus address, or None when the child gets no bus."""
    upstream = bus_upstream(env)
    if upstream is None:
        print(
            "sandbox-run: warning: no session bus found; the child gets none.",
            file=sys.stderr,
        )
        yield None
        return
    exe = shutil.which("xdg-dbus-proxy", path=env.get("PATH"))
    if exe is None:
        print(
            "sandbox-run: warning: xdg-dbus-proxy not found (install the"
            " xdg-dbus-proxy package); keyring tools will not work.",
            file=sys.stderr,
        )
        yield None
        return
    private = os.path.join(tmp, "bus")
    proc = subprocess.Popen(
        [exe, upstream, private, "--filter", "--talk=org.freedesktop.secrets"],
        env=env,
    )
    try:
        deadline = time.monotonic() + PROXY_WAIT_SECONDS
        while not os.path.exists(private) and proc.poll() is None:
            if time.monotonic() > deadline:
                break
            time.sleep(0.05)
        if os.path.exists(private):
            yield f"unix:path={private}"
        else:
            print(
                "sandbox-run: warning: xdg-dbus-proxy did not start; keyring"
                " tools will not work.",
                file=sys.stderr,
            )
            yield None
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def run_sandboxed(opts: Options, landstrip: str, env: dict[str, str]) -> int:
    files = policy_files(opts, env)
    sockets = resolve_supervisor_sockets(landstrip, files)
    if not opts.containers:
        sockets += container_sockets(env)
    with (
        tempfile.TemporaryDirectory(prefix="landstrip-run-") as tmp,
        bus_proxy(env, tmp) as bus,
    ):
        child_env = {**env, "LANDSTRIP_SANDBOXED": "1"}
        child_env.pop("DBUS_SESSION_BUS_ADDRESS", None)
        if bus is not None:
            child_env["DBUS_SESSION_BUS_ADDRESS"] = bus
        overlay = os.path.join(tmp, "overlay.json")
        with open(overlay, "w") as f:
            json.dump(build_overlay(opts, sockets, os.getcwd()), f)
        ours, theirs = socket.socketpair()
        args = [landstrip, "run", "--socket", str(theirs.fileno())]
        for p in [*files, overlay]:
            args += ["-p", p]
        try:
            proc = subprocess.Popen(
                [*args, "--", *opts.cmd],
                pass_fds=(theirs.fileno(),),
                env=child_env,
            )
        except OSError as e:
            raise RunnerError(f"failed to start landstrip: {e}") from e
        finally:
            theirs.close()
        thread = threading.Thread(
            target=monitor, args=(ours, opts.log, sys.stderr), daemon=True
        )
        thread.start()
        signal.signal(signal.SIGINT, lambda *_: None)
        signal.signal(signal.SIGTERM, lambda *_: proc.terminate())
        code = exit_code(proc.wait())
        thread.join(timeout=1)
        ours.close()
        return code


def main(argv: list[str] | None = None) -> int:
    try:
        opts = parse_args(sys.argv[1:] if argv is None else argv)
    except UsageError as e:
        print(f"sandbox-run: {e}\n{USAGE}", file=sys.stderr)
        return 2
    if opts.wrap is not None:
        real = find_real_binary(opts.wrap, os.environ)
        if real is None:
            name = os.path.basename(opts.wrap)
            print(
                f"sandbox-run: real binary not found on PATH: {name}", file=sys.stderr
            )
            return 127
        opts.cmd = [real, *opts.cmd]
    if opts.no_sandbox or os.environ.get("LANDSTRIP_SANDBOXED") == "1":
        try:
            os.execvp(opts.cmd[0], opts.cmd)
        except OSError as e:
            print(f"sandbox-run: {e}", file=sys.stderr)
            return 1
    landstrip = find_landstrip()
    if landstrip is None:
        print(INSTALL_HINT, file=sys.stderr)
        return 127
    try:
        return run_sandboxed(opts, landstrip, dict(os.environ))
    except RunnerError as e:
        print(f"sandbox-run: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
