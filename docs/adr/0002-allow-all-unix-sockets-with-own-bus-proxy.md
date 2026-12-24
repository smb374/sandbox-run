# Allow all Unix sockets, block container sockets, and run our own session-bus proxy

The base policy sets `network.allowAllUnixSockets: true`, so no per-tool socket list exists. gpg, ssh, and Wayland clipboard work with no socket entries (Design 0001, S4). Container sockets (podman, docker) let a process start a container that mounts `$HOME`, and `denyRead` does not block `connect` (S1). So the runner sets `network.supervisorSockets` on every run: the landstrip default set plus the container sockets.

An explicit `supervisorSockets` replaces the defaults and turns off the session-bus proxy of landstrip (S2). So the runner starts its own `xdg-dbus-proxy --filter --talk=org.freedesktop.secrets`. The real bus stays in `supervisorSockets`. If the proxy is missing, the child gets no session bus. It never gets the raw bus.

`gpg` sends its bus address to `gpg-agent`, and the agent gives it to pinentry. So `pinentry-gnome3` uses the filtered bus, even though it runs outside the sandbox. Without the GNOME system prompter on that bus, it falls back to curses and draws over the child's terminal UI. The runner always adds a `--call` rule for the `org.gnome.keyring.internal.Prompter` interface only. It does not check the desktop, because `pinentry-gnome3` also runs on other desktops, such as Hyprland. A `--talk` rule would open every interface of the process that owns the name.

## Considered Options

- Leave `supervisorSockets` unset: a container escape.
- Drop the session bus: breaks the keyring and `gh`.
- A per-tool `allowUnixSockets` list: every new tool that uses a socket breaks first. This is the problem we remove.

## Consequences

`xdg-dbus-proxy` becomes a runtime dependency. An additive `supervisorSockets` in landstrip would remove the own-proxy step. That is an upstream ask, not a blocker.

Where the GNOME system prompter is available, a sandboxed process can open a system password dialog with its own text.
