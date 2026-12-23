#!/usr/bin/env bash
# Verify that the packages in a directory are signed with the published key.
#
# Usage: verify-pkgs.sh <dist-dir> <public-key.asc>
#
# "rpm --checksig" alone exits 0 for an UNSIGNED package ("digests OK"), so the
# output has to say that the signature itself was verified.
set -euo pipefail

fail() { echo "ERROR: $*" >&2; exit 1; }

[[ $# -eq 2 ]] || { echo "usage: $0 <dist-dir> <public-key>" >&2; exit 2; }
dist=$1
pubkey=$2
[[ -f "$pubkey" ]] || fail "no public key at $pubkey"

shopt -s nullglob
rpms=("$dist"/*.rpm)
[[ ${#rpms[@]} -gt 0 ]] || fail "no RPM in $dist"

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

# A private rpm database holding only the published key: "signatures OK" can
# only mean "signed by that key", and the system database is not touched.
rpm --dbpath "$work/rpmdb" --import "$pubkey"
for f in "${rpms[@]}"; do
    out=$(LC_ALL=C rpm --dbpath "$work/rpmdb" --checksig "$f" 2>&1) || fail "$out"
    [[ "$out" == *": digests signatures OK" ]] || fail "not signed: $out"
    echo "OK: $out"
done
