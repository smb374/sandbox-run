#!/usr/bin/env bash
# Installs landstrip (SHA-256 checked), sandbox-run, the policies and the pi shim.
# Everything is downloaded to a temp dir before any installed file changes (D16, D11).
set -euo pipefail

REF=${SANDBOX_RUN_REF:-main}
RAW="https://raw.githubusercontent.com/smb374/sandbox-run/$REF"
BIN="$HOME/.local/bin"
CONFIG="${XDG_CONFIG_HOME:-$HOME/.config}/landstrip"
POLICIES=(policies/base.json policies/pi.json)
YES=0

for arg in "$@"; do
	case "$arg" in
	--yes) YES=1 ;;
	*)
		echo "install.sh: unknown argument: $arg" >&2
		exit 2
		;;
	esac
done

for tool in curl tar sha256sum; do
	command -v "$tool" >/dev/null || {
		echo "install.sh: missing required tool: $tool" >&2
		exit 1
	}
done

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

fetch_landstrip() {
	local target api tag asset url expected actual answer
	case "$(uname -s)-$(uname -m)" in
	Linux-x86_64) target=linux-x64 ;;
	Linux-aarch64) target=linux-arm64 ;;
	*)
		echo "install.sh: no landstrip build for $(uname -s)-$(uname -m)" >&2
		exit 1
		;;
	esac
	api=https://api.github.com/repos/landstrip/landstrip/releases/latest
	tag=$(curl -fsSL "$api" | sed -n 's/.*"tag_name": *"\([^"]*\)".*/\1/p')
	[ -n "$tag" ] || {
		echo "install.sh: cannot resolve the latest landstrip release" >&2
		exit 1
	}
	if [ "$YES" -eq 0 ]; then
		read -r -p "Download landstrip $tag, verify SHA-256, and install to $BIN/landstrip? [y/N] " answer </dev/tty || answer=
		case "$answer" in
		y | Y) ;;
		*)
			echo "install.sh: landstrip skipped; an existing copy stays, else sandbox-run exits 127 until landstrip is installed" >&2
			return 1
			;;
		esac
	fi
	asset="landstrip-landstrip-$target-$tag.tgz"
	url="https://github.com/landstrip/landstrip/releases/download/$tag/$asset"
	curl -fsSL "$url" -o "$TMP/$asset"
	curl -fsSL "$url.sha256" -o "$TMP/$asset.sha256"
	expected=$(cut -d' ' -f1 "$TMP/$asset.sha256")
	actual=$(sha256sum "$TMP/$asset" | cut -d' ' -f1)
	[ "$actual" = "$expected" ] || {
		echo "install.sh: landstrip SHA-256 mismatch: expected $expected, got $actual" >&2
		exit 1
	}
	mkdir "$TMP/landstrip-unpacked"
	tar -xzf "$TMP/$asset" -C "$TMP/landstrip-unpacked"
	[ -f "$TMP/landstrip-unpacked/package/bin/landstrip" ] || {
		echo "install.sh: landstrip tarball has no landstrip binary" >&2
		exit 1
	}
	return 0
}

LANDSTRIP_OK=0
fetch_landstrip && LANDSTRIP_OK=1 || true

curl -fsSL "$RAW/sandbox_run.py" -o "$TMP/sandbox_run.py"
for policy in "${POLICIES[@]}"; do
	curl -fsSL "$RAW/$policy" -o "$TMP/$(basename "$policy")"
done

mkdir -p "$BIN" "$CONFIG"

if [ "$LANDSTRIP_OK" -eq 1 ]; then
	cp "$TMP/landstrip-unpacked/package/bin/landstrip" "$BIN/landstrip"
	chmod 755 "$BIN/landstrip"
	echo "wrote $BIN/landstrip"
fi

cp "$TMP/sandbox_run.py" "$BIN/sandbox-run"
chmod 755 "$BIN/sandbox-run"
echo "wrote $BIN/sandbox-run"

for policy in "${POLICIES[@]}"; do
	name=$(basename "$policy")
	cp "$TMP/$name" "$CONFIG/$name"
	echo "wrote $CONFIG/$name"
done

printf "#!/bin/sh\nexec sandbox-run --wrap \"\$0\" --sandbox-profile pi \"\$@\"\n" >"$BIN/pi"
chmod 755 "$BIN/pi"
echo "wrote $BIN/pi"

if ! command -v xdg-dbus-proxy >/dev/null; then
	echo "install.sh: warning: xdg-dbus-proxy not found (install the xdg-dbus-proxy package); keyring tools will not work." >&2
fi
