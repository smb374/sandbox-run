---
status: draft
created: 2026-12-12
updated: 2026-12-12
revision: 2
synced_with:
---

# sandbox-run

This document defines `sandbox-run`: a Python runner that starts a command under landstrip with a policy, a session-bus proxy, and a monitor. It also defines the policies, the agent shims, and the installer. Decisions (D1 to D17) are in [Decisions](#decisions). The reasons for D1, D4, and D11 are in [ADR 0001](../adr/0001-landstrip-over-nono.md), [ADR 0002](../adr/0002-allow-all-unix-sockets-with-own-bus-proxy.md), and [ADR 0003](../adr/0003-installer-pulls-from-main.md). Terms are in `GLOSSARY.md`.

`synced_with` is the last commit whose code agrees with this document. It is empty until code exists. To find changes that can make it stale, run `git log <synced_with>.. -- sandbox_run.py install.sh policies tests`.

## Background

The runner replaces `scripts/sandbox-run.ts` and the shim code of `scripts/setup.ts` in pi-config. Problems in that code:

- `buildOverlay` has one hard-coded socket entry per tool (Wayland, bus, ssh, gpg, podman). Each new tool that uses a socket breaks first. The root cause is socket gating (D4).
- `main` makes a temp dir and a listening socket only for the monitor. An inherited FD is enough (D5).
- `handleMonitorMessage` replies `MethodNotImplemented` to Ask. It denies only because landstrip treats a malformed reply as deny. The documented reply is a `verdict`.
- `installSandboxShims` gives each shim three internal flags. One `--wrap` flag does the same job (D6).
- `ensureDcgConfig`, used for policies, copies only when the file is missing. Policy fixes never reach installed machines (D7).

## Repo layout

```text
sandbox-run/
  sandbox_run.py        # runner, executable, stdlib only
  install.sh            # installer, pulls from main
  policies/base.json
  policies/pi.json
  tests/test_sandbox_run.py
  TODO.md               # D10 wrapper generator
  README.md             # usage, local.json, xdg-dbus-proxy dependency
  LICENSE               # Apache-2.0
```

## CLI

```text
sandbox-run [--rw DIR] [--ro DIR] [--containers] [--sandbox-policy FILE]
            [--sandbox-profile NAME] [--sandbox-log FILE] [--no-sandbox] -- CMD [ARGS...]
sandbox-run --wrap SHIM_PATH [runner flags mixed with agent args]   # used by shims (D6)
pi [runner flags mixed with pi flags]   # shim: exec sandbox-run --wrap "$0" --sandbox-profile pi "$@"
```

- The `--sandbox-*` prefix avoids collisions with agent flags. `--rw` and `--ro` keep today's meaning.
- No `--no-wayland`, no `--podman` (D4, D14).
- A usage error exits with code 2.
- Both `--flag VALUE` and `--flag=VALUE` work. In wrapper mode, `--` ends the runner flags: all later args go to the agent.
- `--sandbox-profile NAME`: NAME has no path separator and is not `.` or `..`. Otherwise it is a usage error.
- Exit code: the child's code, or 128 plus the signal number if a signal ended it. 127 for a missing landstrip. 1 for a runner error, such as a failed `landstrip resolve` or spawn. The runner never falls back to an unsandboxed run.

## Run flow

1. Parse flags. In wrapper mode, unknown args pass through to the agent.
2. If `--no-sandbox` is given or `LANDSTRIP_SANDBOXED=1` is set: `os.execvp` the command (in wrapper mode, the real binary, D6, D8). Done.
3. Find `landstrip` on PATH, then `~/.local/bin/landstrip`. Missing: exit 127 with an install hint (D12).
4. Policy list, in merge order: `base`, the `--sandbox-profile` names (shims add theirs here), `local` (if present), the `--sandbox-policy` files. Names resolve in `$XDG_CONFIG_HOME/landstrip` (D7). Lists append on merge. For single values the last file wins, so `local` beats shipped policies and explicit files beat `local`.
5. Run `landstrip resolve -p …` on that list. Read `parameters.policy.supervisorSockets` (D15). Do this before step 7 changes the environment.
6. Overlay (a temp file in the run's temp dir, deleted on exit):
   - `filesystem.allowWrite`: the `--rw` paths. `filesystem.allowRead`: the `--ro` paths. Relative paths resolve against the cwd. `~` paths stay as they are.
   - `network.supervisorSockets`: the list from step 5 plus the container sockets, unless `--containers` is given (D14).
7. Session bus (D4): the upstream is `$DBUS_SESSION_BUS_ADDRESS`, else `unix:path=$XDG_RUNTIME_DIR/bus` if that socket exists. If there is an upstream and `xdg-dbus-proxy` is on PATH, start `xdg-dbus-proxy UPSTREAM PRIVATE_SOCK --filter --talk=org.freedesktop.secrets` (`PRIVATE_SOCK` is in the run's temp dir). If `XDG_CURRENT_DESKTOP` contains `GNOME`, add a `--call` rule for the GNOME system prompter ([ADR 0002](../adr/0002-allow-all-unix-sockets-with-own-bus-proxy.md)). Wait up to about 5 s for the socket. Set the child's `DBUS_SESSION_BUS_ADDRESS=unix:path=PRIVATE_SOCK`. If the proxy is missing or does not come up, unset `DBUS_SESSION_BUS_ADDRESS` for the child and warn (D12).
8. `socketpair()`. Spawn `landstrip run --shield container --monitor fd:FD -p … -p OVERLAY -- CMD` with `pass_fds` and `LANDSTRIP_SANDBOXED=1` in the env. A thread reads NUL-framed JSON from the socket (D5). Without `--shield`, current landstrip enforces no policy.
9. The parent ignores SIGINT (the TTY sends it to the child) and forwards SIGTERM. On exit: stop the proxy, remove the temp dir, return the child's exit code. Signal handling has a scope limit (D18).

## Monitor

- `ReportFilesystem`, `ReportNetwork`: append the raw JSON line to the `--sandbox-log` file if given, else drop it.
- Fail: write `landstrip: <error>` to stderr.
- `AskFilesystem`, `AskNetwork`: always reply `{"parameters":{"id":ID,"verdict":"deny"}}`. There are no prompts (D5).
- A denied socket connect gives no Ask and no Report (S3).

## Policy layout

- `base.json`: today's base minus the `allowUnixSockets` entries. Plus `network.allowAllUnixSockets: true`. Plus `/dev/tty` in `allowWrite` (D13). Plus `~/.local/bin/sandbox-run`, `~/.local/bin/landstrip`, `~/.local/bin/landstrip-broker`, and `~/.config/landstrip` in `denyWriteAlways` (D11). Do not set `supervisorSockets` (the runner sets it, D4).
- `pi.json`: today's `pi.json` minus `allowUnixSockets`. It keeps the `~/.pi/agent` write rules, and the pi shim, dcg, and other pi paths in `denyWriteAlways`. The `/run/user/*/cbmem.sock` entry goes away (`allowAllUnixSockets`).
- `local.json`: per machine, not in the repo, never overwritten (D7).
- Lists append on merge, and `*Always` lists only accumulate (landstrip(1), POLICY). A later file cannot remove a base entry. This is why the runner builds `supervisorSockets` for each run: `--containers` must be able to remove entries.

## Installer

Base URL: `https://raw.githubusercontent.com/smb374/sandbox-run/$SANDBOX_RUN_REF`. `SANDBOX_RUN_REF` defaults to `main` (D11).

1. If `landstrip` is not on PATH or in `~/.local/bin`: get the latest landstrip release tag from the GitHub API, download the AppImage and the `.sha256`, verify, extract (`appimage-run -x` if installed, else `--appimage-extract`), and install all files in its `usr/bin` to `~/.local/bin/`. A rerun upgrades it. Ask before the download unless `--yes` is given (D16).
2. Download `sandbox_run.py` to a temp file. Copy it to `~/.local/bin/sandbox-run`, mode 755. No checksum (D11).
3. Download each file in the list `policies/base.json policies/pi.json` (listed in `install.sh`). Copy it into `$XDG_CONFIG_HOME/landstrip/`, overwriting. Print each path written. Never touch `local.json`.
4. Write the `~/.local/bin/pi` shim (D6), mode 755.
5. Warn if `xdg-dbus-proxy` is not on PATH (D12).
6. Needs: bash, curl, sha256sum. landstrip targets: Linux x86_64 and aarch64 (same names as `setup.ts` in pi-config).
7. A failed download stops the install before it changes an installed file. Download all to a temp dir first, then copy.

## No releases

- The repo has no release workflow, no tags, and no `.sha256` files (D11). Tests run locally. They run in CI on pull requests if CI is added later.
- Rule: merge to `main` only what passes `python3 -m unittest`, because every installer run takes `main`.

## Test plan

Tests use stdlib `unittest` (D9).

- Arg parsing: runner flags, `--wrap`, passthrough of unknown flags, `--` handling, missing values.
- Policy resolution: merge order, `local` detection, `$XDG_CONFIG_HOME`, missing profile error.
- Overlay: `--rw` and `--ro` resolution. `supervisorSockets` = resolve output + container sockets. `--containers` removes them.
- Monitor: Ask gives a deny reply with the same id. Report gives a log line. Fail goes to stderr. Split and merged NUL frames.
- Real-binary lookup: skips the shim by realpath, finds the next one on PATH.
- Nesting guard: `LANDSTRIP_SANDBOXED=1` and `--no-sandbox` exec directly.
- Proxy: missing `xdg-dbus-proxy` gives a warning and no `DBUS_SESSION_BUS_ADDRESS` in the child env.
- Missing landstrip: exit 127.
- Live tests copy `policies/*.json` into a temp dir and set `XDG_CONFIG_HOME` to it for the child.
- Live (skipped without `landstrip`): the base policy denies `.env` write and read. A `.env` created after start is denied. A podman socket connect fails. A connect to the real session bus fails. `--containers` allows a podman socket connect when the socket exists.
- `install.sh`: shellcheck. A dry run with `SANDBOX_RUN_REF` set to a local branch is optional.

## Migration from pi-config

1. Build and verify this repo (tests, live run of `pi`). Push to `main`.
2. Before the first install, move local edits in `~/.config/landstrip/{base,pi}.json` to `local.json`. The install overwrites them.
3. In pi-config, `setup.ts` downloads `install.sh` from `main`, shows the URL, asks, and runs it. This replaces `setupLandstrip` and `installSandboxShims`.
4. Delete `scripts/sandbox-run.ts`, `scripts/sandbox-run.test.ts`, `templates/landstrip/`, the shim test in `scripts/setup.test.ts`, and the README sections in pi-config.

## Spikes

Run 2026-12-12 with landstrip 0.23.1. The spike files are throwaway, in `/tmp/spike/` on the dev machine.

- **S1, done.** The default `supervisorSockets` (`landstrip resolve`) are `/run/dbus/system_bus_socket`, `/run/systemd`, `/run/user/1000/bus`, `/run/user/1000/systemd`. Podman is not in it. With `allowAllUnixSockets` alone, a child connects to `/run/user/1000/podman/podman.sock`. An explicit `supervisorSockets` with podman and docker paths blocks it. A directory entry blocks the sockets inside. `denyReadAlways` does not block the connect.
- **S2, done, design changed.** An explicit `supervisorSockets` disables the own bus proxy of landstrip (D4). With the defaults, `busctl --user list` shows only `org.freedesktop.secrets`. The runner's own `xdg-dbus-proxy` works with the explicit list: `gh auth status` reads the keyring, `systemd1` returns ServiceUnknown, and a direct connect to the real bus fails.
- **S3, done.** `--socket FD` with a Python `socketpair` works. A denied write gives one Ask and then Reports. The runner's verdict reply is accepted. Denied supervisor-socket connects give neither.
- **S4, done.** With `base.json`, `allowAllUnixSockets`, and an explicit list: `gpg --list-secret-keys` and `gpg --clearsign` (card key) work. `ssh -T git@github.com` authenticates. `wl-copy` and `wl-paste` round-trip.
- **S5, done 2026-12-23.** On Ubuntu 26.04 with GNOME and landstrip 0.23.1, `git commit -S` from Pi shows the `pinentry-gnome3` dialog and signs. This needs the prompter rule (Run flow, step 7).
- **Not tested:** a pinentry prompt with the screen locked, `--containers` (flag not written), rootless docker at a custom path.

## Decisions

All decisions are settled (user confirmed, 2026-12-12).

| ID | Decision | Reason |
| --- | --- | --- |
| D1 | Keep landstrip. Do not switch to nono. | [ADR 0001](../adr/0001-landstrip-over-nono.md). |
| D2 | New repo `sandbox-run`, separate from pi-config. | pi-config only runs the installer (D11). The runner, policies, and tests live here. |
| D3 | Runner: Python 3.10+ stdlib, one file `sandbox_run.py`. Installer: Bash. | Bash would need `socat` and `jq` for the monitor and the overlay. `install.sh` is download, `sha256sum` and AppImage extraction (landstrip only), and `cp`, and needs no Python before the runner exists. |
| D4 | Do not gate Unix sockets. Block container sockets and the raw session bus. | [ADR 0002](../adr/0002-allow-all-unix-sockets-with-own-bus-proxy.md). The runner sets `supervisorSockets` on every run: the landstrip default set (D15) plus container sockets (D14). It starts its own `xdg-dbus-proxy` (Run flow, step 7). With a session bus but no proxy, the child gets no session bus and one warning (D12). |
| D5 | Monitor over an inherited `socketpair` FD. | No temp listening socket. S3 confirms Ask, Report, and verdict replies. Handling is in [Monitor](#monitor). |
| D6 | Agent wrappers are shell shims that pass arguments. | The shim is `exec sandbox-run --wrap "$0" --sandbox-profile pi "$@"`. `--wrap PATH` turns on wrapper mode. The target name is the basename of PATH. Runner flags are taken from any position. The real binary is the first `name` on PATH whose realpath is not the shim's realpath. Without this the shim finds itself and loops, also on the nesting-guard path (D8). One flag replaces `--passthrough --wrap-target --self-shim`. `install.sh` writes the pi shim now. The D10 generator writes shims later. |
| D7 | Policies ship in the repo. Install overwrites them. | `install.sh` copies `policies/*.json` from `main` to `$XDG_CONFIG_HOME/landstrip/` (default `~/.config/landstrip/`). The README says to put per-machine edits in `local.json`. The runner loads `base` and `local` (if present) by default. Other policies load only from arguments. `--sandbox-profile NAME` resolves to `~/.config/landstrip/NAME.json` (D16). Shims pass their own policies as arguments (D6). |
| D8 | The nesting guard stays. | The runner sets `LANDSTRIP_SANDBOXED=1` for the child. If it is set, or `--no-sandbox` is given, the runner `exec`s the command directly. Nested user namespaces fail otherwise. |
| D9 | Tests use stdlib `unittest`. | `python3 -m unittest`. One live test group is skipped when `landstrip` is missing ([Test plan](#test-plan)). |
| D10 | A wrapper generator for more harnesses (claude, codex, and others) is deferred. | Out of scope now. Recorded in `TODO.md`. |
| D11 | No releases. The installer pulls from `main`. | [ADR 0003](../adr/0003-installer-pulls-from-main.md). `install.sh` copies `sandbox_run.py` (a copy, not a symlink) and the policies. `SANDBOX_RUN_REF` selects another branch or commit for tests. The base policy protects `~/.local/bin/sandbox-run`, `~/.local/bin/landstrip`, `~/.local/bin/landstrip-broker`, and `~/.config/landstrip` from writes. `pi.json` protects the pi shim. |
| D12 | Missing dependencies. | `xdg-dbus-proxy` missing: warn. The message names the package and says that keyring tools will not work. The README documents it. `landstrip` missing at run time: exit 127 with an install hint. Never run unsandboxed as a fallback. |
| D13 | `base.json` allows `/dev/tty` writes. | Added to `allowWrite` next to `/dev/pts`. It removes a denial report on each run. |
| D14 | `--containers` replaces `--podman`. | One flag removes all container sockets from the blocked list: `$XDG_RUNTIME_DIR/podman`, `/run/podman`, `/run/docker.sock`, `/var/run/docker.sock`. `--no-wayland` is removed (D4). |
| D15 | The default socket list comes from `landstrip resolve`. | The runner reads `parameters.policy.supervisorSockets`, adds container sockets, and writes the result to the overlay. It follows landstrip upgrades. Run it before the runner changes `DBUS_SESSION_BUS_ADDRESS`, so the real bus path is in the list. |
| D16 | landstrip from its latest release. sandbox-run from `main`. | `install.sh` asks before it downloads (`--yes` skips). A rerun upgrades. No version pin. `--sandbox-profile NAME` has no repo fallback: the install must have copied the file. |
| D17 | Apache-2.0. | Same as the landstrip CLI package. |
| D18 | The runner does not guard against a signal during launch. | The runner sets the SIGINT no-op first, before it starts a process. It forwards SIGTERM only after landstrip starts, and then it returns the child's exit code. A SIGTERM before that point uses the default action: the runner stops at once. The proxy or the temp dir can then stay behind. A handler cannot close this window. `Popen` starts the child before it returns the handle, and SIGKILL cannot be caught at all. Signal masks and kernel options (`PR_SET_PDEATHSIG`) add code to prevent a rare and harmless leftover. Reviews do not count a signal or race during launch as a finding. |

## Open items

- The container socket list (D14) is rootless and rootful podman plus docker at the paths above. Rootless docker at a custom path is not covered.
- Spikes still open: a pinentry prompt with the screen locked.
- Out of scope: a nono-style network proxy, credential injection, interactive Ask approval, macOS and Windows tuning, a pinned landstrip version.
