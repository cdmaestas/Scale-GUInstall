#!/usr/bin/env bash
# Install the packages in a container with networking disabled, run the server
# and remove them; then the same when upgrading from an old release.
#
# Usage: test-offline-install.sh <image> <dist-dir> <old-dist-dir>
#   <image>         ubuntu:*, debian:* or almalinux:* (picks DEB or RPM)
#   <dist-dir>      the packages under test
#   <old-dist-dir>  a release that ran pip at install time (1.3.0)
# Needs docker. Only the preparation of the images uses the network.
set -euo pipefail

fail() { echo "FAIL: $*" >&2; exit 1; }

[[ $# -eq 3 ]] || { echo "usage: $0 <image> <dist-dir> <old-dist-dir>" >&2; exit 2; }
image=$1
new=$2
old=$3
pkg=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

# fresh: only what the package depends on. upgrade: also what 1.3.0 depended on.
apt='apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends'
case $image in
    ubuntu:*|debian:*) fmt=deb; fresh="$apt python3"; upgrade="$apt python3 python3-venv" ;;
    almalinux:8*|almalinux:9*) fmt=rpm; fresh='dnf install -y -q python3.11'; upgrade=$fresh ;;
    almalinux:10*) fmt=rpm; fresh='dnf install -y -q python3'; upgrade=$fresh ;;
    *) fail "no preparation known for image $image" ;;
esac

name=offline-test-${image//[:.\/]/-}
printf 'FROM %s\nRUN %s\n' "$image" "$fresh" | docker build -q -t "$name-fresh" - >/dev/null
printf 'FROM %s\nRUN %s\n' "$image" "$upgrade" | docker build -q -t "$name-upgrade" - >/dev/null

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir "$work/new" "$work/old"
cp "$new"/*."$fmt" "$work/new/"
cp "$old"/*."$fmt" "$work/old/"
cp "$pkg/probe_server.py" "$work/"
COPYFILE_DISABLE=1 tar -C "$work" -cf "$work.tar" .
trap 'rm -rf "$work" "$work.tar"' EXIT

# Runs inside the container. Arguments: scenario, package format.
inside=$(cat <<'INSIDE'
set -euo pipefail
scenario=$1
fmt=$2
fail() { echo "FAIL [$scenario]: $*" >&2; exit 1; }
ok() { echo "ok [$scenario]: $*"; }
mkdir /t && cd /t && tar xf -
python=$(command -v python3.11 || command -v python3)
venv=/usr/lib/scale-guinstall/venv

# Without these two the test would prove nothing.
if $python -c 'import socket; socket.create_connection(("pypi.org", 443), 3)' 2>/dev/null; then
    fail "the network is reachable"
fi
if $python -c 'import flask' 2>/dev/null; then fail "the image already has Flask"; fi

install_new() {
    if [[ $fmt == deb ]]; then
        dpkg -i new/*.deb >install.log 2>&1 || { cat install.log >&2; fail "dpkg -i failed"; }
    else
        dnf install -y --disablerepo='*' new/*.rpm >install.log 2>&1 || { cat install.log >&2; fail "dnf failed"; }
    fi
    # dnf exits 0 when a scriptlet fails, so look for it.
    if grep -qiE 'scriptlet failed|Error in' install.log; then cat install.log >&2; fail "a package script failed"; fi
    installed
}
installed() {
    if [[ $fmt == deb ]]; then
        dpkg -s scale-guinstall | grep -qx 'Status: install ok installed' || fail "the DEB is not fully installed"
    else
        rpm -q scale-guinstall >/dev/null || fail "the RPM is not installed"
    fi
}
serve() {
    local pid rc=0
    PORT=5099 scale-guinstall >server.log 2>&1 &
    pid=$!
    $python probe_server.py 5099 || { cat server.log >&2; fail "the server check failed"; }
    kill "$pid"
    wait "$pid" || rc=$?
    [[ $rc -eq 143 ]] || { cat server.log >&2; fail "the server had already exited with status $rc"; }
    ok "the server runs"
}
remove() {
    if [[ $fmt == deb ]]; then dpkg -r scale-guinstall >remove.log 2>&1 || { cat remove.log >&2; fail "removal failed"; }
    else rpm -e scale-guinstall >remove.log 2>&1 || { cat remove.log >&2; fail "removal failed"; }
    fi
    [[ ! -e /usr/lib/scale-guinstall ]] || fail "left after removal: $(find /usr/lib/scale-guinstall | head -5)"
    ok "removes cleanly"
}

case $scenario in
    fresh)
        install_new; ok "installs with the network disabled"
        serve
        remove
        ;;
    upgrade)
        # The old release, installed offline, is in the state users are stuck in.
        if [[ $fmt == deb ]]; then
            if dpkg -i old/*.deb >old.log 2>&1; then fail "the old release installed cleanly offline"; fi
        else
            rpm -i old/*.rpm >old.log 2>&1 || { cat old.log >&2; fail "rpm -i of the old release failed"; }
        fi
        [[ -d $venv ]] || fail "the old release left no venv, so its cleanup is not being tested"
        install_new; ok "upgrades the broken old release with the network disabled"
        [[ ! -e $venv ]] || fail "the old venv was not removed"
        serve
        remove
        ;;
    running)
        install_new
        mkdir $venv    # as an older release leaves it
        printf '#!/bin/sh\nexit 0\n' >/tmp/systemctl && chmod 755 /tmp/systemctl
        mv -f /tmp/systemctl /usr/bin/systemctl    # reports the service as active
        if [[ $fmt == deb ]]; then dpkg -i new/*.deb >install.log 2>&1
        else rpm -U --replacepkgs new/*.rpm >install.log 2>&1
        fi
        grep -q 'still running the previous version' install.log || { cat install.log >&2; fail "no restart notice"; }
        [[ -d $venv ]] || fail "the venv was removed under a running service"
        ok "keeps the old venv while the service runs, and says so"
        # A service that cannot be stopped must block removal, not be ignored.
        printf '#!/bin/sh\n[ "$1" = stop ] && exit 1\nexit 0\n' >/usr/bin/systemctl
        if [[ $fmt == deb ]]; then
            if dpkg -r scale-guinstall >remove.log 2>&1; then fail "removed although the service did not stop"; fi
        elif rpm -e scale-guinstall >remove.log 2>&1; then
            fail "removed although the service did not stop"
        fi
        [[ -f /usr/lib/scale-guinstall/scale-server.py ]] || fail "files removed from under a running service"
        ok "refuses removal while the service cannot be stopped"
        printf '#!/bin/sh\nexit 0\n' >/usr/bin/systemctl
        remove
        ;;
    *) fail "unknown scenario" ;;
esac
INSIDE
)

for scenario in fresh upgrade running; do
    prepared=$name-fresh
    [[ $scenario == upgrade ]] && prepared=$name-upgrade
    docker run --rm -i --network none "$prepared" bash -c "$inside" _ "$scenario" "$fmt" <"$work.tar" \
        || fail "$image: scenario '$scenario'"
done
echo "PASS: $image ($fmt)"
