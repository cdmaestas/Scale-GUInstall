#!/usr/bin/env bash
# Sign the RPM and DEB in a directory, then verify both.
#
# Usage: GPG_PRIVATE_KEY="$(cat key.asc)" \
#        sign-pkgs.sh <dist-dir> <public-key.asc> <debsig-policy.pol>
#
# The private key is imported into a temporary GNUPGHOME that is removed on exit.
# It must have no passphrase.
set -euo pipefail

fail() { echo "ERROR: $*" >&2; exit 1; }

[[ $# -eq 3 ]] || { echo "usage: $0 <dist-dir> <public-key> <policy>" >&2; exit 2; }
dist=$1
pubkey=$2
policy=$3
[[ -n "${GPG_PRIVATE_KEY:-}" ]] || fail "GPG_PRIVATE_KEY is empty or unset"
[[ -f "$pubkey" ]] || fail "no public key at $pubkey"
[[ -f "$policy" ]] || fail "no debsig policy at $policy"

shopt -s nullglob
rpms=("$dist"/*.rpm)
debs=("$dist"/*.deb)
[[ ${#rpms[@]} -gt 0 && ${#debs[@]} -gt 0 ]] || fail "expected an RPM and a DEB in $dist"

GNUPGHOME=$(mktemp -d)
export GNUPGHOME
trap 'gpgconf --kill all; rm -rf "$GNUPGHOME"' EXIT

# debsigs uses gpg's default digest, which can be SHA1 (rejected by verifiers),
# and it has no option that reaches gpg. So it has to be set here.
echo 'digest-algo SHA256' >"$GNUPGHOME/gpg.conf"
printf '%s\n' "$GPG_PRIVATE_KEY" | gpg --batch --quiet --import

fpr=$(gpg --batch --show-keys --with-colons "$pubkey" | awk -F: '/^fpr/{print $10; exit}')
[[ -n "$fpr" ]] || fail "no key found in $pubkey"

listing=$(gpg --batch --with-colons --list-secret-keys "$fpr") \
    || fail "GPG_PRIVATE_KEY is not the key published in $pubkey ($fpr)"
# Field 15 of the "sec" record is "#" when only the subkeys' secrets are present.
[[ $(awk -F: '/^sec/{print $15; exit}' <<<"$listing") != '#' ]] \
    || fail "GPG_PRIVATE_KEY lacks the primary secret key $fpr, which signs the DEB"

ids=$(grep -oE 'id="[^"]*"' "$policy" | sort -u) || fail "no id= attributes in $policy"
[[ "$ids" == "id=\"$fpr\"" ]] \
    || fail "$policy does not carry the fingerprint $fpr in every id= (update it after a key rotation)"

rpmsign --define "__gpg $(command -v gpg)" --define "_gpg_sign_cmd_extra_args --batch" \
    --define "_gpg_name $fpr" --addsign "${rpms[@]}"

# The "!" forces the primary key. gpg would otherwise sign with a signing
# subkey, and debsig-verify looks its policy up by the key that signed.
for f in "${debs[@]}"; do
    debsigs --sign=origin --default-key="$fpr!" "$f"
done

"$(dirname "${BASH_SOURCE[0]}")/verify-pkgs.sh" "$dist" "$pubkey" "$policy"
