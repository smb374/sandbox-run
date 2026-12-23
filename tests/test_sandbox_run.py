import io
import json
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import sandbox_run

FAKE_LANDSTRIP = f"""#!{sys.executable}
import json, os, signal, sys, time

if sys.argv[1] == "--version":
    print("landstrip " + os.environ.get("FAKE_VERSION", "0.24.0"))
    sys.exit(0)
rec = {{
    "argv": sys.argv[1:],
    "sandboxed": os.environ.get("LANDSTRIP_SANDBOXED"),
    "dbus": os.environ.get("DBUS_SESSION_BUS_ADDRESS"),
}}
if sys.argv[1] == "resolve":
    if os.environ.get("FAKE_RESOLVE_FAIL"):
        print("boom", file=sys.stderr)
        sys.exit(3)
    rec["kind"] = "resolve"
    out = {{"parameters": {{"policy": {{"supervisorSockets": json.loads(os.environ.get("FAKE_SOCKETS", "[]"))}}}}}}
    sys.stdout.write(os.environ.get("FAKE_RESOLVE_RAW") or json.dumps(out) + "\\0")
else:
    rec["kind"] = "run"
    if os.environ.get("FAKE_HANG"):
        code = int(os.environ["FAKE_HANG"])
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(code))
    with open([a for a in sys.argv if a.endswith("overlay.json")][0]) as f:
        rec["overlay"] = json.load(f)
with open(os.environ["FAKE_REC"], "a") as f:
    f.write(json.dumps(rec) + "\\n")
if rec["kind"] == "run":
    if os.environ.get("FAKE_HANG"):
        time.sleep(30)
    if os.environ.get("FAKE_SIGNAL"):
        os.kill(os.getpid(), int(os.environ["FAKE_SIGNAL"]))
    sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
"""


class RunnerCase(unittest.TestCase):
    """Runs sandbox_run.py as a subprocess with a fake landstrip on PATH."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        fake = self.bin / "landstrip"
        fake.write_text(FAKE_LANDSTRIP)
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        self.config = self.tmp / "config" / "landstrip"
        self.config.mkdir(parents=True)
        for name in ("base", "pi"):
            (self.config / f"{name}.json").write_text("{}")
        self.rec = self.tmp / "rec.jsonl"

    def run_runner(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        full_env = {
            "PATH": f"{self.bin}",
            "HOME": str(self.tmp),
            "XDG_CONFIG_HOME": str(self.tmp / "config"),
            "FAKE_REC": str(self.rec),
            **env,
        }
        return subprocess.run(
            [sys.executable, str(ROOT / "sandbox_run.py"), *args],
            env=full_env,
            capture_output=True,
            text=True,
            cwd=self.tmp,
            timeout=20,
        )

    def start_runner(self, *args: str, **env: str) -> subprocess.Popen[str]:
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "sandbox_run.py"), *args],
            env={
                "PATH": f"{self.bin}",
                "HOME": str(self.tmp),
                "XDG_CONFIG_HOME": str(self.tmp / "config"),
                "FAKE_REC": str(self.rec),
                **env,
            },
            stderr=subprocess.PIPE,
            text=True,
            cwd=self.tmp,
        )
        self.addCleanup(lambda: (proc.kill(), proc.communicate(timeout=10)))
        return proc

    def wait_for(self, path: Path) -> None:
        deadline = time.monotonic() + 10
        while not path.exists():
            self.assertLess(time.monotonic(), deadline, f"{path} never appeared")
            time.sleep(0.02)

    def records(self) -> list[dict]:
        return [json.loads(line) for line in self.rec.read_text().splitlines()]


class TestArgs(unittest.TestCase):
    def test_arg_flags_and_equals(self) -> None:
        opts = sandbox_run.parse_args(
            [
                "--rw", "a", "--rw=b", "--ro", "c", "--sandbox-policy=p.json",
                "--sandbox-profile", "pi", "--sandbox-log=l.log", "--no-sandbox",
                "--", "cmd", "--rw", "x",
            ]
        )  # fmt: skip
        self.assertEqual(opts.rw, ["a", "b"])
        self.assertEqual(opts.ro, ["c"])
        self.assertEqual(opts.policies, ["p.json"])
        self.assertEqual(opts.profiles, ["pi"])
        self.assertEqual(opts.log, "l.log")
        self.assertTrue(opts.no_sandbox)
        self.assertEqual(opts.cmd, ["cmd", "--rw", "x"])

    def test_arg_usage_error_exits_2(self) -> None:
        for argv in (["--rw"], ["--bogus", "--", "x"], ["--rw", "a"], []):
            with self.subTest(argv=argv):
                with self.assertRaises(sandbox_run.UsageError):
                    sandbox_run.parse_args(argv)
        proc = subprocess.run(
            [sys.executable, str(ROOT / "sandbox_run.py"), "--bogus"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("usage:", proc.stderr)

    def test_arg_bad_profile_name(self) -> None:
        for name in ("a/b", ".", "..", ""):
            with self.subTest(name=name):
                with self.assertRaises(sandbox_run.UsageError):
                    sandbox_run.parse_args(["--sandbox-profile", name, "--", "x"])

    def test_arg_wrap_passthrough(self) -> None:
        opts = sandbox_run.parse_args(
            ["-p", "--rw", "a", "--wrap", "/s/pi", "x", "--sandbox-profile=pi",
             "--", "--rw", "b"]
        )  # fmt: skip
        self.assertEqual(opts.wrap, "/s/pi")
        self.assertEqual(opts.rw, ["a"])
        self.assertEqual(opts.profiles, ["pi"])
        self.assertEqual(opts.cmd, ["-p", "x", "--rw", "b"])
        self.assertEqual(sandbox_run.parse_args(["--wrap=/s/pi"]).wrap, "/s/pi")

    def test_arg_wrap_missing_value(self) -> None:
        for argv in (
            ["--wrap"],
            ["--wrap", "/s/pi", "--rw"],
            ["--wrap", "/s/pi", "--rw", "--"],
            ["--wrap", "/s/pi", "--rw", "--no-sandbox"],
        ):
            with self.subTest(argv=argv):
                with self.assertRaises(sandbox_run.UsageError):
                    sandbox_run.parse_args(argv)


class TestRunner(RunnerCase):
    def make_shim_and_real(self) -> Path:
        shim_dir = self.tmp / "shimbin"
        real_dir = self.tmp / "realbin"
        shim_dir.mkdir()
        real_dir.mkdir()
        shim = shim_dir / "pi"
        shim.write_text("#!/bin/sh\nexit 99\n")
        shim.chmod(0o755)
        real = real_dir / "pi"
        real.write_text(f"#!{sys.executable}\nimport sys; print(sys.argv[1:])\n")
        real.chmod(0o755)
        link_dir = self.tmp / "linkbin"
        link_dir.mkdir()
        (link_dir / "pi").symlink_to(shim)
        return shim

    def test_wrap_finds_real_binary_skipping_shim(self) -> None:
        shim = self.make_shim_and_real()
        path = os.pathsep.join(
            [str(self.tmp / "linkbin"), str(shim.parent), str(self.tmp / "realbin")]
        )
        proc = self.run_runner(
            "--wrap", str(shim), "--no-sandbox", "-x", "--", "--rw", PATH=path
        )
        self.assertEqual(proc.stdout.strip(), "['-x', '--rw']", proc.stderr)
        self.assertFalse(self.rec.exists())
        proc = self.run_runner(
            "--wrap", str(shim), "y", PATH=str(shim.parent), LANDSTRIP_SANDBOXED="1"
        )
        self.assertEqual(proc.returncode, 127)
        self.assertIn("real binary not found", proc.stderr)
        proc = self.run_runner(
            "--wrap", str(shim), "y", PATH=path, LANDSTRIP_SANDBOXED="1"
        )
        self.assertEqual(proc.stdout.strip(), "['y']", proc.stderr)

    def test_nesting_guard_execs_directly(self) -> None:
        cmd = [sys.executable, "-c", "print('direct')"]
        for args, env in (
            (["--", *cmd], {"LANDSTRIP_SANDBOXED": "1"}),
            (["--no-sandbox", "--", *cmd], {}),
        ):
            with self.subTest(args=args):
                proc = self.run_runner(*args, **env)
                self.assertEqual(proc.stdout.strip(), "direct")
                self.assertFalse(self.rec.exists())

    def test_missing_landstrip_exits_127(self) -> None:
        (self.bin / "landstrip").unlink()
        proc = self.run_runner("--", "true")
        self.assertEqual(proc.returncode, 127)
        self.assertIn("landstrip not found", proc.stderr)

    def test_landstrip_directory_at_fallback_exits_127(self) -> None:
        (self.bin / "landstrip").unlink()
        (self.tmp / ".local" / "bin" / "landstrip").mkdir(parents=True)
        proc = self.run_runner("--", "true")
        self.assertEqual(proc.returncode, 127)
        self.assertIn("landstrip not found", proc.stderr)

    def test_incomplete_resolve_fails_closed(self) -> None:
        for raw in (
            '{"parameters":{"policy":{}}}',
            '{"parameters":{"policy":{"supervisorSockets":"x"}}}',
            '{"parameters":{"policy":{"supervisorSockets":[1]}}}',
        ):
            with self.subTest(raw=raw):
                self.rec.unlink(missing_ok=True)
                proc = self.run_runner("--", "true", FAKE_RESOLVE_RAW=raw)
                self.assertEqual(proc.returncode, 1, proc.stderr)
                self.assertEqual([r["kind"] for r in self.records()], ["resolve"])

    def test_log_open_failure_exits_1_without_running(self) -> None:
        proc = self.run_runner("--sandbox-log", str(self.tmp), "--", "true")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("sandbox log", proc.stderr)
        self.assertEqual([r["kind"] for r in self.records()], ["resolve"])

    def test_log_fifo_exits_1_without_running(self) -> None:
        fifo = self.tmp / "log"
        os.mkfifo(fifo)
        proc = self.run_runner("--sandbox-log", str(fifo), "--", "true")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("sandbox log", proc.stderr)
        self.assertEqual([r["kind"] for r in self.records()], ["resolve"])

    def test_log_char_device_exits_1_without_running(self) -> None:
        proc = self.run_runner("--sandbox-log", os.devnull, "--", "true")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("not a regular file", proc.stderr)
        self.assertEqual([r["kind"] for r in self.records()], ["resolve"])

    def test_missing_log_is_created(self) -> None:
        log = self.tmp / "new.log"
        proc = self.run_runner("--sandbox-log", str(log), "--", "true")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(log.is_file())

    def test_sigint_ignored_before_any_spawn(self) -> None:
        reached: list[bool] = []

        def fake_resolve(*_: object) -> list[str]:
            os.kill(os.getpid(), signal.SIGINT)
            reached.append(True)
            raise sandbox_run.RunnerError("stop")

        old_int = signal.getsignal(signal.SIGINT)
        old_term = signal.getsignal(signal.SIGTERM)
        self.addCleanup(signal.signal, signal.SIGINT, old_int)
        self.addCleanup(signal.signal, signal.SIGTERM, old_term)
        signal.signal(signal.SIGINT, signal.default_int_handler)
        opts = sandbox_run.parse_args(["--", "true"])
        with mock.patch.object(sandbox_run, "resolve_supervisor_sockets", fake_resolve):
            with self.assertRaises(sandbox_run.RunnerError):
                sandbox_run.run_sandboxed(opts, "landstrip", {})
        self.assertEqual(reached, [True])

    def test_sigterm_forwarded_returns_child_exit_code(self) -> None:
        proc = self.start_runner("--", "true", FAKE_HANG="7")
        self.wait_for(self.rec)
        deadline = time.monotonic() + 10
        while len(self.rec.read_text().splitlines()) < 2:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)
        proc.send_signal(signal.SIGTERM)
        self.assertEqual(proc.wait(timeout=10), 7)

    def test_policy_merge_order(self) -> None:
        (self.config / "local.json").write_text("{}")
        explicit = self.tmp / "extra.json"
        explicit.write_text("{}")
        proc = self.run_runner(
            "--sandbox-profile", "pi", "--sandbox-policy", str(explicit), "--", "true"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        resolve, run = self.records()
        expected = [str(self.config / f"{n}.json") for n in ("base", "pi", "local")] + [
            str(explicit)
        ]
        for rec in (resolve, run):
            ps = [
                a for i, a in enumerate(rec["argv"]) if i and rec["argv"][i - 1] == "-p"
            ]
            self.assertEqual(ps[: len(expected)], expected)
        self.assertEqual(run["argv"][-2:], ["--", "true"])

    def test_missing_profile_exits_1(self) -> None:
        proc = self.run_runner("--sandbox-profile", "nope", "--", "true")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("nope.json", proc.stderr)

    def test_legacy_landstrip_uses_socket_flag(self) -> None:
        proc = self.run_runner("--", "true", FAKE_VERSION="0.23.1")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv = self.records()[1]["argv"]
        self.assertTrue(argv[argv.index("--socket") + 1].isdigit())
        self.assertNotIn("--monitor", argv)

    def test_overlay_rw_ro_and_sockets(self) -> None:
        proc = self.run_runner(
            "--containers", "--rw", "out", "--rw", "~/w", "--ro", "/abs", "--", "true",
            FAKE_SOCKETS='["/run/user/1000/bus"]',
        )  # fmt: skip
        self.assertEqual(proc.returncode, 0, proc.stderr)
        run = self.records()[1]
        self.assertEqual(
            run["overlay"],
            {
                "filesystem": {
                    "allowWrite": [str(self.tmp / "out"), "~/w"],
                    "allowRead": ["/abs"],
                },
                "network": {"supervisorSockets": ["/run/user/1000/bus"]},
            },
        )
        self.assertEqual(run["sandboxed"], "1")
        overlay_path = [a for a in run["argv"] if a.endswith("overlay.json")][0]
        self.assertFalse(os.path.exists(overlay_path))
        self.assertTrue(
            run["argv"][run["argv"].index("--monitor") + 1].startswith("fd:")
        )
        self.assertNotIn("--socket", run["argv"])
        self.assertEqual(run["argv"][-2:], ["--", "true"])
        self.rec.unlink()
        proc = self.run_runner(
            "--", "true",
            FAKE_SOCKETS='["/run/user/1000/bus"]', XDG_RUNTIME_DIR="/run/user/1000",
        )  # fmt: skip
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            self.records()[1]["overlay"]["network"]["supervisorSockets"],
            [
                "/run/user/1000/bus",
                "/run/user/1000/podman/podman.sock",
                "/run/podman",
                "/run/docker.sock",
                "/var/run/docker.sock",
            ],
        )

    def test_exit_code_signal_128(self) -> None:
        self.assertEqual(
            self.run_runner("--", "true", FAKE_SIGNAL="15").returncode, 143
        )
        self.assertEqual(self.run_runner("--", "true", FAKE_EXIT="7").returncode, 7)
        proc = self.run_runner("--", "true", FAKE_RESOLVE_FAIL="1")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("resolve failed", proc.stderr)


class TestBusProxy(RunnerCase):
    def fake_proxy(self) -> Path:
        """Install a fake proxy. It records argv, makes the socket, and logs SIGTERM."""
        marker = self.tmp / "proxy-started"
        self.proxy_term = self.tmp / "proxy-term"
        fake = self.bin / "xdg-dbus-proxy"
        fake.write_text(
            f"#!{sys.executable}\n"
            "import json, os, signal, socket, sys, time\n"
            f"def term(*_):\n    open({str(self.proxy_term)!r}, 'w').close()\n    sys.exit(0)\n"
            "signal.signal(signal.SIGTERM, term)\n"
            f"json.dump(sys.argv[1:], open({str(marker)!r}, 'w'))\n"
            "if os.environ.get('FAKE_PROXY_REGULAR'):\n"
            "    open(sys.argv[2], 'w').close()\n"
            "    sys.exit(0)\n"
            "s = socket.socket(socket.AF_UNIX)\n"
            "s.bind(sys.argv[2])\n"
            "time.sleep(30)\n"
        )
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        return marker

    def test_proxy_starts_and_child_gets_private_bus(self) -> None:
        marker = self.fake_proxy()
        raw = "unix:path=/nonexistent/raw-bus"
        proc = self.run_runner("--", "true", DBUS_SESSION_BUS_ADDRESS=raw)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        upstream, private, *flags = json.loads(marker.read_text())
        self.assertEqual(upstream, raw)
        self.assertEqual(flags, ["--filter", "--talk=org.freedesktop.secrets"])
        self.assertEqual(self.records()[1]["dbus"], f"unix:path={private}")
        self.assertNotEqual(self.records()[1]["dbus"], raw)

    def test_prompter_rule_only_on_gnome(self) -> None:
        marker = self.fake_proxy()
        secrets = "--talk=org.freedesktop.secrets"
        prompter = (
            "--call=org.gnome.keyring.SystemPrompter="
            "org.gnome.keyring.internal.Prompter.*@/org/gnome/keyring/Prompter"
        )
        for desktop, rules in (
            ("GNOME", [secrets, prompter]),
            ("ubuntu:GNOME", [secrets, prompter]),
            ("Hyprland", [secrets]),
            ("", [secrets]),
        ):
            with self.subTest(desktop=desktop):
                proc = self.run_runner(
                    "--", "true",
                    DBUS_SESSION_BUS_ADDRESS="unix:path=/nonexistent/raw-bus",
                    XDG_CURRENT_DESKTOP=desktop,
                )  # fmt: skip
                self.assertEqual(proc.returncode, 0, proc.stderr)
                flags = json.loads(marker.read_text())[2:]
                self.assertEqual(flags, ["--filter", *rules])

    def test_proxy_stopped_on_exit(self) -> None:
        self.fake_proxy()
        proc = self.run_runner(
            "--", "true", DBUS_SESSION_BUS_ADDRESS="unix:path=/nonexistent/raw-bus"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(self.proxy_term.exists())

    def test_regular_file_is_not_a_bus_socket(self) -> None:
        run_dir = self.tmp / "run"
        run_dir.mkdir()
        (run_dir / "bus").write_text("")
        proc = self.run_runner("--", "true", XDG_RUNTIME_DIR=str(run_dir))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("session bus", proc.stderr)
        self.assertIsNone(self.records()[1]["dbus"])
        self.fake_proxy()
        proc = self.run_runner(
            "--", "true",
            DBUS_SESSION_BUS_ADDRESS="unix:path=/nonexistent/raw-bus",
            FAKE_PROXY_REGULAR="1",
        )  # fmt: skip
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("did not start", proc.stderr)
        self.assertIsNone(self.records()[-1]["dbus"])

    def test_proxy_spawn_error_warns_and_unsets_bus(self) -> None:
        fake = self.bin / "xdg-dbus-proxy"
        fake.write_text("#!/nonexistent/interpreter\n")
        fake.chmod(0o755)
        proc = self.run_runner(
            "--", "true", DBUS_SESSION_BUS_ADDRESS="unix:path=/nonexistent/raw-bus"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(proc.stderr.strip().splitlines()), 1)
        self.assertIn("did not start", proc.stderr)
        self.assertIsNone(self.records()[1]["dbus"])

    def test_proxy_missing_warns_and_unsets_bus(self) -> None:
        raw = "unix:path=/nonexistent/raw-bus"
        proc = self.run_runner("--", "true", DBUS_SESSION_BUS_ADDRESS=raw)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(proc.stderr.strip().splitlines()), 1)
        self.assertIn("xdg-dbus-proxy", proc.stderr)
        self.assertIn("keyring", proc.stderr)
        self.assertIsNone(self.records()[1]["dbus"])
        self.assertNotIn(raw, proc.stderr)

    def test_no_upstream_bus_no_proxy(self) -> None:
        marker = self.fake_proxy()
        proc = self.run_runner("--", "true")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(proc.stderr.strip().splitlines()), 1)
        self.assertIn("session bus", proc.stderr)
        self.assertFalse(marker.exists())
        self.assertIsNone(self.records()[1]["dbus"])


class TestMonitor(unittest.TestCase):
    def start(
        self, log: str | None = None
    ) -> tuple[socket.socket, io.StringIO, threading.Thread]:
        ours, theirs = socket.socketpair()
        self.addCleanup(theirs.close)
        theirs.settimeout(5)
        err = io.StringIO()
        log_file = open(log, "a") if log else None
        thread = threading.Thread(
            target=sandbox_run.monitor, args=(ours, log_file, err)
        )
        thread.start()
        return theirs, err, thread

    @staticmethod
    def frame(method: str, **params: object) -> bytes:
        return (
            json.dumps(
                {
                    "method": f"io.github.landstrip.Monitor.{method}",
                    "parameters": params,
                }
            ).encode()
            + b"\0"
        )

    def read_reply(self, sock: socket.socket) -> dict:
        return json.loads(self.read_frames(sock, 1)[0])

    def read_frames(self, sock: socket.socket, count: int) -> list[bytes]:
        buf = b""
        while buf.count(b"\0") < count:
            chunk = sock.recv(4096)
            if not chunk:
                self.fail("monitor closed the socket before replying")
            buf += chunk
        return buf.split(b"\0")[:count]

    def test_read_frames_fails_on_eof(self) -> None:
        ours, theirs = socket.socketpair()
        self.addCleanup(theirs.close)
        ours.close()
        with self.assertRaises(AssertionError):
            self.read_frames(theirs, 1)

    def test_monitor_ask_gets_deny_reply(self) -> None:
        sock, _, thread = self.start()
        sock.sendall(self.frame("Ask", id=42))
        self.assertEqual(
            self.read_reply(sock), {"parameters": {"id": 42, "verdict": "deny"}}
        )
        sock.close()
        thread.join()

    def test_monitor_report_logs(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            log = os.path.join(d, "log")
            sock, _, thread = self.start(log)
            sock.sendall(self.frame("Report", path="/x"))
            sock.close()
            thread.join()
            lines = Path(log).read_text().splitlines()
            self.assertEqual(len(lines), 1)
            self.assertEqual(json.loads(lines[0])["parameters"], {"path": "/x"})
        sock, _, thread = self.start()
        sock.sendall(self.frame("Report", path="/x"))
        sock.close()
        thread.join()

    def test_monitor_fail_to_stderr(self) -> None:
        sock, err, thread = self.start()
        sock.sendall(self.frame("Fail", error="SANDBOX_SETUP_FAILED"))
        sock.close()
        thread.join()
        self.assertEqual(err.getvalue(), "landstrip: SANDBOX_SETUP_FAILED\n")

    def test_monitor_split_and_merged_frames(self) -> None:
        sock, _, thread = self.start()
        data = self.frame("Ask", id=1) + self.frame("Ask", id=2)
        sock.sendall(data[:10])
        time.sleep(0.1)
        sock.sendall(data[10:])
        replies = [json.loads(f)["parameters"]["id"] for f in self.read_frames(sock, 2)]
        self.assertEqual(replies, [1, 2])
        sock.close()
        thread.join()


@unittest.skipUnless(sandbox_run.find_landstrip(), "landstrip not installed")
class TestLive(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        config = self.tmp / "config" / "landstrip"
        shutil.copytree(ROOT / "policies", config)
        self.env = {**os.environ, "XDG_CONFIG_HOME": str(self.tmp / "config")}
        self.env.pop("LANDSTRIP_SANDBOXED", None)
        self.work = self.tmp / "work"
        self.work.mkdir()

    def sh(self, script: str, *flags: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                str(ROOT / "sandbox_run.py"),
                *flags,
                "--",
                "sh",
                "-c",
                script,
            ],
            env=self.env,
            cwd=self.work,
            capture_output=True,
            text=True,
        )

    def test_live_env_write_denied(self) -> None:
        (self.work / ".env").write_text("SECRET=1")
        control = self.sh("echo ok > allowed.txt")
        self.assertEqual(control.returncode, 0, control.stderr)
        self.assertNotEqual(self.sh("echo x >> .env").returncode, 0)
        self.assertNotEqual(self.sh("cat .env").returncode, 0)
        self.assertEqual((self.work / ".env").read_text(), "SECRET=1")

    def test_live_session_bus_connect_fails(self) -> None:
        raw = os.environ.get("DBUS_SESSION_BUS_ADDRESS", "")
        path = (
            raw.split("=", 1)[1].split(",")[0] if raw.startswith("unix:path=") else ""
        )
        path = path or os.path.join(os.environ.get("XDG_RUNTIME_DIR", ""), "bus")
        if not sandbox_run.is_socket(path):
            self.skipTest("no real session bus")
        control = socket.socket(socket.AF_UNIX)
        self.addCleanup(control.close)
        control.connect(path)
        script = (
            f'{sys.executable} -c "import socket,sys\n'
            "s=socket.socket(socket.AF_UNIX)\n"
            f"try: s.connect('{path}')\n"
            "except PermissionError: print('denied'); sys.exit(0)\n"
            'sys.exit(3)"'
        )
        proc = self.sh(script)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "denied")

    def test_live_podman_socket_blocked(self) -> None:
        sock = os.path.join(
            os.environ.get("XDG_RUNTIME_DIR", ""), "podman", "podman.sock"
        )
        if not os.path.exists(sock):
            self.skipTest("no podman socket")
        script = f"{sys.executable} -c \"import socket; s=socket.socket(socket.AF_UNIX); s.connect('{sock}')\""
        self.assertNotEqual(self.sh(script).returncode, 0)
        self.assertEqual(self.sh(script, "--containers").returncode, 0)


if __name__ == "__main__":
    unittest.main()
