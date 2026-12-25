#!/usr/bin/env bash
# Build the RPM and DEB in scratch copies of the tree and check what came out.
# Run by CI ("Package checks"). Writes nothing to the tree.
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)

fail() { echo "FAIL: $*" >&2; exit 1; }
ok()   { echo "ok: $*"; }

# expect_fail <what> <expected output> <command...>
expect_fail() {
    local what=$1 want=$2 out
    shift 2
    if out=$("$@" 2>&1); then fail "$what was accepted: $out"; fi
    [[ "$out" == *"$want"* ]] || fail "$what failed for the wrong reason: $out"
    ok "$what is rejected"
}

for tool in rpm rpmbuild rpmsign dpkg dpkg-deb gpg gpgconf debsigs debsig-verify; do
    command -v "$tool" >/dev/null || fail "$tool is required"
done

WORK=$(mktemp -d)
cleanup() {
    local home
    for home in "$WORK"/gnupg-*; do
        if [[ -d "$home" ]]; then gpgconf --homedir "$home" --kill all; fi
    done
    rm -rf "$WORK"
}
trap cleanup EXIT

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

(umask 077 && build rc 9.9.0-rc.1)    # a hardened build host must not change modes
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

# ── RPM and DEB install the same files with the same modes ───────────────────
parity=$ROOT/packaging/check-parity.sh
for v in rc final; do
    "$parity" "$WORK/$v"/dist/*.rpm "$WORK/$v"/dist/*.deb || fail "$v packages differ"
done

# The check itself must notice a changed mode and a missing file.
tampered() {  # name, command to run inside the unpacked DEB
    dpkg-deb -R "$WORK"/final/dist/*.deb "$WORK/$1"
    (cd "$WORK/$1" && bash -c "$2")
    dpkg-deb -Zgzip --root-owner-group -b "$WORK/$1" "$WORK/$1.deb" >/dev/null
}
tampered mode "chmod 0755 usr/lib/scale-guinstall/scale-server.py"
tampered missing "rm usr/lib/scale-guinstall/help.html"
expect_fail "a DEB with a different file mode" "differ in paths or modes" \
    "$parity" "$WORK"/final/dist/*.rpm "$WORK/mode.deb"
expect_fail "a DEB with a missing file" "differ in paths or modes" \
    "$parity" "$WORK"/final/dist/*.rpm "$WORK/missing.deb"

# ── The packages carry exactly the locked dependencies, as pure Python ───────
# (Checked on the DEB; the parity check above covers the RPM.)
contents=$(dpkg-deb -c "$WORK"/final/dist/*.deb | awk '{print $6}')
locked=$(sed -nE 's/^([A-Za-z0-9_.-]+)==([^ ]+) .*/\1-\2/p' "$ROOT/packaging/requirements.lock" \
    | tr '[:upper:]' '[:lower:]' | LC_ALL=C sort)
shipped=$(sed -nE 's|^\./usr/lib/scale-guinstall/vendor/([^/]+)\.dist-info/$|\1|p' <<<"$contents" \
    | tr '[:upper:]' '[:lower:]' | LC_ALL=C sort)
[[ -n "$locked" && "$shipped" == "$locked" ]] \
    || fail "vendored packages differ from requirements.lock: shipped [$shipped] locked [$locked]"
ok "vendored: $(tr '\n' ' ' <<<"$shipped")"
if grep -E '\.(so|pyd|pyc)$' <<<"$contents"; then fail "compiled files in the DEB"; fi
ok "no compiled files"

# ── Directory modes do not depend on the build host's umask ──────────────────
closed=$(dpkg-deb -c "$WORK"/rc/dist/*.deb | awk '$1 ~ /^d/ && $1 != "drwxr-xr-x" {print $1, $6}')
[[ -z "$closed" ]] || fail "directories built under umask 077 are not 0755: $closed"
ok "directories are 0755 even when built under umask 077"

# ── No build leftovers in the DEB's control area ─────────────────────────────
ctrl=$(dpkg-deb --ctrl-tarfile "$WORK"/final/dist/*.deb | tar -tf - | sed 's|^\./||' | grep . | LC_ALL=C sort | tr '\n' ' ')
[[ "$ctrl" == "changelog control postinst postrm prerm " ]] || fail "unexpected DEB control files: $ctrl"
ok "DEB control files: $ctrl"

# ── Signing and verification, with throwaway keys ────────────────────────────
pubkey=$ROOT/packaging/RPM-GPG-KEY-scale-guinstall
policy=$ROOT/packaging/scale-guinstall-debsig-policy.pol
sign=$ROOT/packaging/sign-pkgs.sh
verify=$ROOT/packaging/verify-pkgs.sh

published_fpr=$(gpg --batch --show-keys --with-colons "$pubkey" | awk -F: '/^fpr/{print $10; exit}')
[[ $(grep -oE 'id="[^"]*"' "$policy" | sort -u) == "id=\"$published_fpr\"" ]] \
    || fail "the committed debsig policy does not match the committed public key"
ok "the committed debsig policy matches the committed public key"

# keygen <name>: a key shaped like the release key (primary plus signing
# subkey), in its own GNUPGHOME. Writes <name>.asc, <name>.key and <name>.pol.
keygen() {
    local home=$WORK/gnupg-$1 fpr
    mkdir -m 700 "$home"
    echo no-auto-check-trustdb >"$home/gpg.conf"
    GNUPGHOME=$home gpg --batch --quiet --passphrase '' \
        --quick-generate-key "throwaway $1 <$1@example.invalid>" rsa3072 cert,sign 1d
    fpr=$(GNUPGHOME=$home gpg --batch --with-colons --list-secret-keys | awk -F: '/^fpr/{print $10; exit}')
    GNUPGHOME=$home gpg --batch --quiet --passphrase '' --quick-add-key "$fpr" rsa3072 sign 1d
    GNUPGHOME=$home gpg --batch --armor --export "$fpr" >"$WORK/$1.asc"
    GNUPGHOME=$home gpg --batch --armor --export-secret-keys "$fpr" >"$WORK/$1.key"
    sed "s/$published_fpr/$fpr/g" "$policy" >"$WORK/$1.pol"
}
keygen release
keygen other

# copy <dir>: an unsigned RPM and DEB in $WORK/<dir>
copy() { mkdir "$WORK/$1"; cp "$WORK"/final/dist/*.rpm "$WORK"/final/dist/*.deb "$WORK/$1/"; }
# sign_with <key file> <name of pubkey/policy> <dir>
sign_with() { GPG_PRIVATE_KEY=$(cat "$1") "$sign" "$WORK/$3" "$WORK/$2.asc" "$WORK/$2.pol"; }

copy unsigned
copy signed
copy wrongkey
sign_with "$WORK/release.key" release signed >"$WORK/sign.log" 2>&1 || { cat "$WORK/sign.log" >&2; fail "signing"; }
sign_with "$WORK/other.key" other wrongkey >"$WORK/sign.log" 2>&1 || { cat "$WORK/sign.log" >&2; fail "signing"; }

"$verify" "$WORK/signed" "$WORK/release.asc" "$WORK/release.pol" >/dev/null \
    || fail "correctly signed packages were rejected"
ok "a signed RPM and DEB are accepted"

expect_fail "an unsigned RPM" "not signed" "$verify" "$WORK/unsigned" "$WORK/release.asc" "$WORK/release.pol"
expect_fail "an RPM signed by another key" "NOT OK" "$verify" "$WORK/wrongkey" "$WORK/release.asc" "$WORK/release.pol"

# Only rpm 6 can build a package whose signature rpm 4 cannot see.
if [[ $(rpmsign --help) == *--rpmv6* ]]; then
    cp -R "$WORK/final" "$WORK/format6"
    sed -i 's/_rpmformat 4/_rpmformat 6/' "$WORK/format6/packaging/build-pkg.sh"
    "$WORK/format6/packaging/build-pkg.sh" >"$WORK/format6/build.log" 2>&1 || { cat "$WORK/format6/build.log" >&2; fail "build in format 6"; }
    expect_fail "an RPM whose signature EL8 and EL9 cannot see" "no signature that rpm 4" \
        sign_with "$WORK/release.key" release format6/dist
fi

mkdir "$WORK/unsigned-deb" "$WORK/wrongkey-deb"
cp "$WORK"/signed/*.rpm "$WORK"/unsigned/*.deb "$WORK/unsigned-deb/"
cp "$WORK"/signed/*.rpm "$WORK"/wrongkey/*.deb "$WORK/wrongkey-deb/"
expect_fail "an unsigned DEB" "debsig-verify rejected" "$verify" "$WORK/unsigned-deb" "$WORK/release.asc" "$WORK/release.pol"
expect_fail "a DEB signed by another key" "debsig-verify rejected" "$verify" "$WORK/wrongkey-deb" "$WORK/release.asc" "$WORK/release.pol"

copy refused
GNUPGHOME=$WORK/gnupg-release gpg --batch --armor --export-secret-subkeys >"$WORK/subkeys.key"
: >"$WORK/empty.key"
expect_fail "an empty signing key" "empty or unset" sign_with "$WORK/empty.key" release refused
expect_fail "a key other than the published one" "not the key published" sign_with "$WORK/other.key" release refused
expect_fail "a key without its primary secret" "lacks the primary secret key" sign_with "$WORK/subkeys.key" release refused
expect_fail "a stale debsig policy" "does not carry the fingerprint" \
    env GPG_PRIVATE_KEY="$(cat "$WORK/release.key")" "$sign" "$WORK/refused" "$WORK/release.asc" "$policy"
