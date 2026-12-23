#!/usr/bin/env bash
# Build the RPM and DEB in scratch copies of the tree and check what came out.
# Run by CI ("Package checks"). Writes nothing to the tree.
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)

fail() { echo "FAIL: $*" >&2; exit 1; }
ok()   { echo "ok: $*"; }

for tool in rpm rpmbuild dpkg dpkg-deb; do
    command -v "$tool" >/dev/null || fail "$tool is required"
done

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

# build <name> <version>: copy the sources, stamp the version, build both formats
build() {
    local dir=$WORK/$1
    mkdir -p "$dir"
    cp -R "$ROOT/packaging" "$dir/packaging"
    cp "$ROOT"/{scale-server.py,Scale-GUInstall.html,help.html,README.md,CHANGELOG.md} "$dir/"
    rm -rf "$dir/packaging/.stage" "$dir/packaging/.rpmbuild" "$dir/packaging/.deb"
    "$dir/packaging/set-version.sh" "$2" >/dev/null
    "$dir/packaging/build-pkg.sh" >"$dir/build.log" 2>&1 || { cat "$dir/build.log" >&2; fail "build of $2"; }
    local made
    made=("$dir"/dist/*.rpm "$dir"/dist/*.deb)
    [[ -f "${made[0]}" && -f "${made[1]}" ]] || { cat "$dir/build.log" >&2; fail "$2 did not produce an RPM and a DEB"; }
}

build rc    9.9.0-rc.1
build final 9.9.0

# ── A release candidate must upgrade to the final release ────────────────────
rc_deb=$(dpkg-deb -f "$WORK"/rc/dist/*.deb Version)
final_deb=$(dpkg-deb -f "$WORK"/final/dist/*.deb Version)
dpkg --compare-versions "$rc_deb" lt "$final_deb" || fail "DEB $rc_deb does not sort before $final_deb"
ok "DEB $rc_deb sorts before $final_deb"

rc_rpm=$(rpm -qp --qf '%{VERSION}' "$WORK"/rc/dist/*.rpm)
final_rpm=$(rpm -qp --qf '%{VERSION}' "$WORK"/final/dist/*.rpm)
[[ $(rpm --eval "%{lua:print(rpm.vercmp('$rc_rpm', '$final_rpm'))}") == -1 ]] \
    || fail "RPM $rc_rpm does not sort before $final_rpm"
ok "RPM $rc_rpm sorts before $final_rpm"
