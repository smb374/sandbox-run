# sandbox-run

A runner that starts a command under landstrip with a policy, a session-bus proxy, and a monitor.

## Language

**Runner**:
The `sandbox-run` program. It builds the policy list and the **Overlay**, starts landstrip, and runs the **Monitor**.
_Avoid_: Wrapper (that is the **Shim**), launcher

**Shim**:
A small shell script in `~/.local/bin` with the name of an agent. It calls the **Runner** in **Wrapper mode** with its own **Profile**.
_Avoid_: Wrapper, alias

**Wrapper mode**:
The **Runner** mode that `--wrap` turns on. The **Runner** takes its own flags from any position and passes all other args to the real agent binary.
_Avoid_: Passthrough mode

**Profile**:
A policy file that `--sandbox-profile NAME` selects by name from the landstrip config directory. It merges after `base`.
_Avoid_: Preset, config

**Overlay**:
A temporary policy file that the **Runner** makes for one run. It holds the `--rw` and `--ro` paths and the **Supervisor socket** list.
_Avoid_: Override

**Supervisor socket**:
A Unix socket that landstrip blocks for the child. The **Runner** builds the list for each run.
_Avoid_: Blocked socket

**Monitor**:
The thread of the **Runner** that reads landstrip events from the inherited socketpair and replies to Ask events with deny.
_Avoid_: Supervisor, listener

**Nesting guard**:
The check that makes the **Runner** `exec` the command directly when `LANDSTRIP_SANDBOXED=1` is set or `--no-sandbox` is given.
_Avoid_: Recursion guard
