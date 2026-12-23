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

for tool in curl sha256sum; do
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
	asset="landstrip-$tag-$target.AppImage"
	url="https://github.com/landstrip/landstrip/releases/download/$tag/$asset"
	curl -fsSL "$url" -o "$TMP/$asset"
	curl -fsSL "$url.sha256" -o "$TMP/$asset.sha256"
	expected=$(cut -d' ' -f1 "$TMP/$asset.sha256")
	actual=$(sha256sum "$TMP/$asset" | cut -d' ' -f1)
	[ "$actual" = "$expected" ] || {
		echo "install.sh: landstrip SHA-256 mismatch: expected $expected, got $actual" >&2
		exit 1
	}
	chmod 755 "$TMP/$asset"
	if command -v appimage-run >/dev/null; then
		appimage-run -x "$TMP/squashfs-root" "$TMP/$asset" >/dev/null || exit 1
	else
		(cd "$TMP" && "./$asset" --appimage-extract >/dev/null) || exit 1
	fi
	[ -f "$TMP/squashfs-root/usr/bin/landstrip" ] || {
		echo "install.sh: cannot extract the landstrip binary from $asset" >&2
		exit 1
	}
	return 0
}

# Installs the extracted binaries, not the AppImage: on NixOS, appimage-run prints
# to stdout and runs landstrip from ~/.cache, which the sandbox can write.
LANDSTRIP_OK=0
fetch_landstrip && LANDSTRIP_OK=1 || true

curl -fsSL "$RAW/sandbox_run.py" -o "$TMP/sandbox_run.py"
for policy in "${POLICIES[@]}"; do
	curl -fsSL "$RAW/$policy" -o "$TMP/$(basename "$policy")"
done

mkdir -p "$BIN" "$CONFIG"

if [ "$LANDSTRIP_OK" -eq 1 ]; then
	for binary in "$TMP"/squashfs-root/usr/bin/*; do
		name=$(basename "$binary")
		cp "$binary" "$BIN/$name"
		chmod 755 "$BIN/$name"
		echo "wrote $BIN/$name"
	done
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
