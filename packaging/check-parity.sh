#!/usr/bin/env bash
# Fail unless the built RPM and DEB install the same files with the same modes.
#
# Usage: check-parity.sh <package.rpm> <package.deb>
#
# Documented differences (the only ones allowed):
#   - Directories are not compared. A DEB lists every parent directory, while
#     the RPM owns only the ones under /usr/lib/scale-guinstall.
# Everything else must match: files and symlinks, their modes and link targets,
# and the upstream version. If a difference is ever intended, list it here with
# the reason and filter it below.
set -euo pipefail
export LC_ALL=C

fail() { echo "ERROR: $*" >&2; exit 1; }

[[ $# -eq 2 ]] || { echo "usage: $0 <package.rpm> <package.deb>" >&2; exit 2; }
rpm_pkg=$1
deb_pkg=$2
[[ -f "$rpm_pkg" ]] || fail "not found: $rpm_pkg"
[[ -f "$deb_pkg" ]] || fail "not found: $deb_pkg"

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

# One line per file: "<mode> <path>", plus " -> <target>" for a symlink.
rpm -qp --nosignature --qf '[%{FILEMODES:perms} %{FILENAMES} %{FILELINKTOS}\n]' "$rpm_pkg" \
    | awk '$1 !~ /^d/ {print $1, $2 ($3 == "" ? "" : " -> " $3)}' | sort -k2 >"$work/rpm"
dpkg-deb -c "$deb_pkg" \
    | awk '$1 !~ /^d/ {p = $6; sub(/^\./, "", p); print $1, p ($7 == "->" ? " -> " $8 : "")}' \
    | sort -k2 >"$work/deb"
[[ -s "$work/rpm" && -s "$work/deb" ]] || fail "one of the packages lists no files"

rpm_ver=$(rpm -qp --nosignature --qf '%{VERSION}' "$rpm_pkg")
deb_ver=$(dpkg-deb -f "$deb_pkg" Version)
[[ "$rpm_ver" == "${deb_ver%-*}" ]] || fail "versions differ: RPM $rpm_ver, DEB $deb_ver"

diff -u --label RPM --label DEB "$work/rpm" "$work/deb" \
    || fail "the RPM and DEB differ in paths or modes (see the diff above)"
echo "OK: $(wc -l <"$work/rpm") files, identical paths and modes, version $rpm_ver"
