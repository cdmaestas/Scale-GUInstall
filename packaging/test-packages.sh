#!/usr/bin/env bash
# Build the RPM and DEB in scratch copies of the tree and check what came out.
# Run by CI ("Package checks"). Writes nothing to the tree.
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)

fail() { echo "FAIL: $*" >&2; exit 1; }
ok()   { echo "ok: $*"; }

for tool in rpm rpmbuild rpmsign dpkg dpkg-deb gpg gpgconf; do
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

# ── Signature verification, with throwaway keys ──────────────────────────────
# expect_fail <what> <expected output> <command...>
expect_fail() {
    local what=$1 want=$2 out
    shift 2
    if out=$("$@" 2>&1); then fail "$what was accepted: $out"; fi
    [[ "$out" == *"$want"* ]] || fail "$what failed for the wrong reason: $out"
    ok "$what is rejected"
}

# keygen <name>: a key shaped like the release key (primary plus signing subkey),
# in its own GNUPGHOME. Sets FPR and writes the public half to $WORK/<name>.asc.
keygen() {
    local home=$WORK/gnupg-$1
    mkdir -m 700 "$home"
    GNUPGHOME=$home gpg --batch --quiet --no-auto-check-trustdb --passphrase '' \
        --quick-generate-key "throwaway $1 <$1@example.invalid>" rsa3072 cert,sign 1d
    FPR=$(GNUPGHOME=$home gpg --with-colons --list-secret-keys | awk -F: '/^fpr/{print $10; exit}')
    GNUPGHOME=$home gpg --batch --quiet --no-auto-check-trustdb --passphrase '' --quick-add-key "$FPR" rsa3072 sign 1d
    GNUPGHOME=$home gpg --armor --export "$FPR" >"$WORK/$1.asc"
}

keygen release
release_fpr=$FPR
keygen other
other_fpr=$FPR

verify=$ROOT/packaging/verify-pkgs.sh
mkdir "$WORK/unsigned" "$WORK/signed" "$WORK/wrongkey"
cp "$WORK"/final/dist/*.rpm "$WORK/unsigned/"
cp "$WORK"/final/dist/*.rpm "$WORK/signed/"
cp "$WORK"/final/dist/*.rpm "$WORK/wrongkey/"
GNUPGHOME=$WORK/gnupg-release rpmsign --define "__gpg $(command -v gpg)" --define "_gpg_name $release_fpr" --addsign "$WORK"/signed/*.rpm >/dev/null
GNUPGHOME=$WORK/gnupg-other rpmsign --define "__gpg $(command -v gpg)" --define "_gpg_name $other_fpr" --addsign "$WORK"/wrongkey/*.rpm >/dev/null

expect_fail "an unsigned RPM" "not signed" "$verify" "$WORK/unsigned" "$WORK/release.asc"
expect_fail "an RPM signed by another key" "NOT OK" "$verify" "$WORK/wrongkey" "$WORK/release.asc"
"$verify" "$WORK/signed" "$WORK/release.asc" >/dev/null || fail "a correctly signed RPM was rejected"
ok "a correctly signed RPM is accepted"
