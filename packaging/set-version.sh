#!/usr/bin/env bash
# Stamp a release version into the packaging files.
#
# Usage: set-version.sh <tag-without-leading-v>   e.g. 1.4.0 or 1.4.0-rc.1
#
# Prints the package version. A prerelease "-" becomes "~", which both rpm and
# dpkg sort BEFORE the final release (1.4.0~rc.1 < 1.4.0). A "." would sort
# after it, so the final release would never upgrade over the rc.
set -euo pipefail

[[ $# -eq 1 ]] || { echo "usage: $0 <version>" >&2; exit 2; }
tag=$1
if [[ ! "$tag" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[A-Za-z0-9.]+)?$ ]]; then
    echo "ERROR: '$tag' is not X.Y.Z or X.Y.Z-suffix (one '-'; suffix of letters, digits and dots)" >&2
    exit 1
fi
# Through a variable: a bare ~ in the replacement is tilde-expanded to $HOME on
# bash 5, and \~ keeps its backslash on bash 3.2.
tilde='~'
ver=${tag//-/$tilde}

pkg=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

stamp() {  # file, awk condition, replacement line
    local tmp
    tmp=$(mktemp)
    # Through ENVIRON, not -v, which would eat the backslashes in the man page.
    LINE="$3" awk "$2"' {print ENVIRON["LINE"]; next} 1' "$1" >"$tmp"
    cat "$tmp" >"$1"    # overwrite in place so the file keeps its mode
    rm -f "$tmp"
    grep -qxF -- "$3" "$1" || { echo "ERROR: could not stamp the version into $1" >&2; exit 1; }
}

stamp "$pkg/scale-guinstall.spec" '/^Version:/' "Version:        $ver"
stamp "$pkg/debian/control"       '/^Version:/' "Version: $ver"
stamp "$pkg/debian/changelog"     'NR==1'       "scale-guinstall ($ver-1) unstable; urgency=low"
stamp "$pkg/build-pkg.sh"         '/^VERSION=/' "VERSION=\"$ver\""

stamp "$pkg/scale-guinstall.1"    '/^\.TH /'   ".TH SCALE\\-GUINSTALL 1 \"$(date -u +%Y-%m-%d)\" \"$ver\" \"Scale GUInstall\""

printf '%s\n' "$ver"
