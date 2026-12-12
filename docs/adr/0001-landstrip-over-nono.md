# Use landstrip, not nono, as the sandbox

On Linux, nono refuses to start when a deny path is inside an allowed directory ([#384](https://github.com/nolabs-ai/nono/discussions/384), [#1592](https://github.com/nolabs-ai/nono/discussions/1592)). The base policy needs that pattern: `**/.env`, `.git/hooks`, and `.git/config` under the writable `.`, and `~/.gnupg/private-keys-v1.d` under the writable `~/.gnupg`. landstrip checks literal and glob denials at access time, so it also covers files created after start (landstrip(1), POLICY, Filesystem). We use landstrip.

## Consequences

landstrip has one main maintainer. We accept that risk.
