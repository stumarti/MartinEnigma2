#!/bin/sh
# Update Halo on the box from GitHub: the latest release, or a branch's
# latest pushed code (for development).
#
# On the box (SSH/telnet):
#   wget -qO- https://raw.githubusercontent.com/stumarti/MartinEnigma2/main/tools/box-update.sh | sh
#   ... | sh -s -- --branch main      # a branch's latest code
#   ... | sh -s -- --no-restart       # don't restart the GUI afterwards
# From a desktop clone:
#   python3 tools/boxview.py update [--branch NAME]
#
# Release:  downloads the plugin and skin packages of the latest release,
#           checks them against SHA256SUMS with Halo's own update code, and
#           reinstalls them with opkg (also undoes a branch install).
# Branch:   copies the branch's plugin and skin over the installed ones and
#           sets the version to <VERSION>+git.<commit>. Halo's updater reads
#           that as <VERSION>, so it leaves the build alone until a newer
#           release appears. Install a release first.
#
# The repo comes from --repo, else the one baked into the installed plugin,
# else stumarti/MartinEnigma2.
set -eu

# Everything runs from main(), called on the last line: when this script is
# piped into sh, the shell has read all of it before anything runs, so no
# command can swallow the rest of the script from stdin.

PLUGIN_PKG=enigma2-plugin-extensions-halo
# Overridable for testing.
GITHUB=${HALO_GITHUB:-https://github.com}
RAW=${HALO_RAW:-https://raw.githubusercontent.com}
PLUGIN_DIR=${HALO_PLUGIN_DIR:-/usr/lib/enigma2/python/Plugins/Extensions/Halo}
SKIN_DIR=${HALO_SKIN_DIR:-/usr/share/enigma2/Halo}
VERSION_FILE=${HALO_VERSION_FILE:-/etc/halo-version}

fetch() {  # fetch URL FILE
	if command -v curl >/dev/null 2>&1; then
		curl -fsSL -o "$2" "$1"
	else
		wget -q -O "$2" "$1"
	fi || {
		echo "Download failed: $1" >&2
		echo "(No HTTPS in this image's wget? Install curl.)" >&2
		exit 1
	}
}

bakedRepo() {
	sed -n 's/.*"repo": *"\([^"]*\)".*/\1/p' "$PLUGIN_DIR/release.json" 2>/dev/null | head -n 1
}

installRelease() {
	# Reuse Halo's own update code (downloads, SHA256SUMS checks). On a box
	# without Halo yet, take it from the repo.
	core=$PLUGIN_DIR
	if [ ! -f "$core/updatecore.py" ]; then
		core=$tmp/core
		mkdir -p "$core"
		fetch "$RAW/$repo/main/src/plugin/Halo/updatecore.py" "$core/updatecore.py"
	fi
	echo "Downloading the latest release of $repo..."
	mkdir -p "$tmp/ipk"
	python3 - "$core" "$repo" "$tmp/ipk" <<'PY' || exit 1
import os, sys
sys.path.insert(0, sys.argv[1])
import updatecore
repo, out = sys.argv[2], sys.argv[3]
updatecore.API_LATEST = os.environ.get("HALO_API_LATEST", updatecore.API_LATEST)
release = updatecore.fetchLatestRelease(repo)
plan = updatecore.planUpdate(release, "0", None, [])
if not plan["packages"]:
	sys.exit("The latest release of %s has no Halo packages." % repo)
sums = updatecore.expectedChecksums(release)
for asset in plan["packages"]:
	name = asset["name"]
	if name not in sums:
		sys.exit("No checksum for %s, so not installing it." % name)
	updatecore.downloadFile(asset["browser_download_url"], os.path.join(out, name), sums[name])
	print("  %s (checksum OK)" % name)
print("Release %s" % plan["version"])
PY
	# --force-reinstall: a branch install has the same version number, and
	# its files must be put back.
	opkg install --force-reinstall "$tmp"/ipk/*.ipk </dev/null
}

installBranch() {  # installBranch BRANCH
	if ! opkg status "$PLUGIN_PKG" </dev/null 2>/dev/null | grep -q "install ok installed"; then
		echo "Install a Halo release first (run this without --branch), then update to a branch." >&2
		exit 1
	fi
	echo "Downloading branch '$1' of $repo..."
	fetch "$GITHUB/$repo/archive/refs/heads/$1.tar.gz" "$tmp/src.tar.gz"
	tar -xzf "$tmp/src.tar.gz" -C "$tmp"
	top=$(ls -d "$tmp"/*/src/plugin/Halo 2>/dev/null | head -n 1)
	[ -n "$top" ] || { echo "No Halo plugin in that branch." >&2; exit 1; }
	top=${top%/src/plugin/Halo}

	# GitHub's tarballs record the commit in their first header.
	commit=$(gzip -dc "$tmp/src.tar.gz" | head -c 1024 \
		| grep -a -o 'comment=[0-9a-f]\{40\}' | head -n 1 | cut -c9-15) || commit=""
	version="$(tr -d '[:space:]' < "$top/VERSION")+git.${commit:-$(date +%Y%m%d%H%M)}"

	cp -R "$top/src/plugin/Halo/." "$PLUGIN_DIR/"
	if [ -d "$SKIN_DIR" ]; then
		cp -R "$top/src/skin/Halo/." "$SKIN_DIR/"
	else
		echo "The Halo skin isn't installed; updated the plugin only."
	fi
	echo "$version" > "$VERSION_FILE"
	if [ -f "$PLUGIN_DIR/release.json" ]; then
		sed -i "s/\"version\": *\"[^\"]*\"/\"version\": \"$version\"/" "$PLUGIN_DIR/release.json"
	fi
	rm -rf "$PLUGIN_DIR/__pycache__"
	python3 -m compileall -q "$PLUGIN_DIR" </dev/null >/dev/null 2>&1 || true
	echo "Installed $1 ($version)."
}

main() {
	branch=""
	repo=""
	restart=1
	while [ $# -gt 0 ]; do
		case "$1" in
			--branch|--repo)
				[ $# -ge 2 ] || { echo "$1 needs a value" >&2; exit 2; }
				if [ "$1" = --branch ]; then branch=$2; else repo=$2; fi
				shift 2 ;;
			--no-restart) restart=0; shift ;;
			-h|--help) echo "usage: box-update.sh [--branch NAME] [--repo OWNER/NAME] [--no-restart]"; exit 0 ;;
			*) echo "unknown option: $1" >&2; exit 2 ;;
		esac
	done
	[ -n "$repo" ] || repo=$(bakedRepo)
	[ -n "$repo" ] || repo=stumarti/MartinEnigma2

	tmp=$(mktemp -d /tmp/halo-boxupdate.XXXXXX)
	trap 'rm -rf "$tmp"' EXIT

	if [ -z "$branch" ]; then
		installRelease
	else
		installBranch "$branch"
	fi

	if [ "$restart" = 1 ]; then
		echo "Restarting the GUI..."
		init 4 </dev/null && sleep 3 && init 3 </dev/null
	else
		echo "Restart the GUI to load it: init 4 && sleep 3 && init 3"
	fi
}

main "$@"
