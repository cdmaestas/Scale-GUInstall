#!/usr/bin/env bash
# Verify that the packages in a directory are signed with the published key.
#
# Usage: verify-pkgs.sh <dist-dir> <public-key.asc> <debsig-policy.pol>
#
# "rpm --checksig" alone exits 0 for an UNSIGNED package ("digests OK"), so the
# output has to say that the signature itself was verified.
set -euo pipefail

fail() { echo "ERROR: $*" >&2; exit 1; }

[[ $# -eq 3 ]] || { echo "usage: $0 <dist-dir> <public-key> <policy>" >&2; exit 2; }
dist=$1
pubkey=$2
policy=$3
[[ -f "$pubkey" ]] || fail "no public key at $pubkey"
[[ -f "$policy" ]] || fail "no debsig policy at $policy"

shopt -s nullglob
rpms=("$dist"/*.rpm)
debs=("$dist"/*.deb)
[[ ${#rpms[@]} -gt 0 && ${#debs[@]} -gt 0 ]] || fail "expected an RPM and a DEB in $dist"

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

# A private rpm database holding only the published key: "signatures OK" can
# only mean "signed by that key", and the system database is not touched.
rpm --dbpath "$work/rpmdb" --import "$pubkey"
for f in "${rpms[@]}"; do
    out=$(LC_ALL=C rpm --dbpath "$work/rpmdb" --checksig "$f" 2>&1) || fail "$out"
    [[ "$out" == *": digests signatures OK" ]] || fail "not signed: $out"
    # rpm 6 also accepts signatures that EL8 and EL9 cannot see. They read these tags.
    sig=$(rpm --dbpath "$work/rpmdb" -qp --qf '%|RSAHEADER?{y}|%|DSAHEADER?{y}|' "$f")
    [[ -n "$sig" ]] || fail "$f has no signature that rpm 4 (EL8, EL9) can read"
    echo "OK: $out"
done

# debsig-verify is pointed at a private keyring and policy, so nothing under
# /etc or /usr/share is needed or changed.
fpr=$(gpg --batch --show-keys --with-colons "$pubkey" | awk -F: '/^fpr/{print $10; exit}')
[[ -n "$fpr" ]] || fail "no key found in $pubkey"
mkdir -p "$work/policies/$fpr" "$work/keyrings/$fpr"
cp "$policy" "$work/policies/$fpr/generic.pol"
gpg --batch --dearmor <"$pubkey" >"$work/keyrings/$fpr/debsig.gpg"
for f in "${debs[@]}"; do
    debsig-verify --policies-dir "$work/policies" --keyrings-dir "$work/keyrings" "$f" \
        || fail "debsig-verify rejected $f"
done
