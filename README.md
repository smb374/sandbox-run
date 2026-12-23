# sandbox-run
A wrapper for landstrp

## Install

```text
bash install.sh [--yes]
```

- Downloads the `landstrip` AppImage from its latest release (SHA-256 checked), extracts it, and installs all its binaries (`landstrip`, `landstrip-broker`) to `~/.local/bin/`. It uses `appimage-run` for the extraction if that is installed (NixOS). It asks first; `--yes` skips the question. A rerun upgrades it. Linux x86_64 and aarch64 only.
- Installs `sandbox-run` to `~/.local/bin/sandbox-run` and the `pi` shim to `~/.local/bin/pi`.
- Copies `policies/base.json` and `policies/pi.json` to `$XDG_CONFIG_HOME/landstrip/` (default `~/.config/landstrip/`). It never touches `local.json`.
- Downloads everything first. A failed download changes no installed file.
- `SANDBOX_RUN_REF` selects the git ref to download from (default `main`).
- Needs `curl` and `sha256sum`. Warns if `xdg-dbus-proxy` is missing.

## Usage

```text
sandbox-run [--rw DIR] [--ro DIR] [--sandbox-policy FILE]
            [--sandbox-profile NAME] [--sandbox-log FILE] [--containers] [--no-sandbox] -- CMD [ARGS...]
```

- `--rw DIR`: allow writes to DIR. `--ro DIR`: allow reads of DIR. Relative paths resolve against the cwd. `~` paths stay as they are.
- `--sandbox-policy FILE`: add a policy file. Later files win for single values.
- `--sandbox-profile NAME`: add `$XDG_CONFIG_HOME/landstrip/NAME.json` (default `~/.config/landstrip/`). NAME has no path separator.
- `--sandbox-log FILE`: append each landstrip report as one JSON line to FILE.
- `--containers`: allow CMD to connect to the container sockets `$XDG_RUNTIME_DIR/podman/podman.sock`, `/run/podman`, `/run/docker.sock`, and `/var/run/docker.sock`. Without it, these connects are blocked.
- `--no-sandbox`: run CMD directly. The runner also does this when `LANDSTRIP_SANDBOXED=1` is set.
- `--wrap SHIM_PATH`: wrapper mode, used by shims (`exec sandbox-run --wrap "$0" --sandbox-profile pi "$@"`). Runner flags are taken from any position before `--`; `--` ends them. All other args go to the agent unchanged. The agent is the first `basename(SHIM_PATH)` on PATH whose realpath differs from the shim's. No `-- CMD` is needed.
- Both `--flag VALUE` and `--flag=VALUE` work. A usage error exits with code 2.

Policies merge in this order: `base`, the `--sandbox-profile` names, `local` (if present), the `--sandbox-policy` files.

Put per-machine policy edits in `$XDG_CONFIG_HOME/landstrip/local.json`. The installer overwrites `base.json` and never touches `local.json`.

The runner starts `xdg-dbus-proxy` (a runtime dependency; install the `xdg-dbus-proxy` package) with `--filter --talk=org.freedesktop.secrets` on a private socket and gives CMD that socket as `DBUS_SESSION_BUS_ADDRESS`. On GNOME (`XDG_CURRENT_DESKTOP` contains `GNOME`), it also allows calls to the GNOME system prompter, so that `pinentry-gnome3` shows its dialog and does not fall back to curses on CMD's terminal. CMD never gets the raw session bus. If there is no session bus, or `xdg-dbus-proxy` is missing or does not start, CMD gets no `DBUS_SESSION_BUS_ADDRESS`, the runner warns once on stderr, and keyring tools will not work.

Exit code: the exit code of CMD, or 128 plus the signal number if a signal ended it. 127 if `landstrip` is not found on PATH or in `~/.local/bin`. 1 for a runner error. The runner never runs CMD unsandboxed as a fallback.
