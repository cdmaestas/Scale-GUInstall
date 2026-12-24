#!/usr/bin/env bash
# Install each prototype with networking disabled, start the server, call it,
# then remove the package. Usage: matrix.sh <variant:image>...
cd "$(dirname "$0")" || exit 1
mkdir -p results

test_one='
mkdir -p /t && cd /t && tar xf -
v=$1
echo "arch=$(uname -m)"
if command -v dpkg >/dev/null; then dpkg -i $v.deb >install.log 2>&1; rc=$?
else rpm -i $v.rpm >install.log 2>&1; rc=$?; fi
if [ $v = B ] && [ $rc = 0 ]; then
  { tar xzf B-wheels.tar.gz && /usr/lib/scale-guinstall/venv/bin/pip install -q --no-index --find-links ./wheels flask waitress; } >>install.log 2>&1 || rc=$?
fi
echo "install exit=$rc"
grep -iE "error|warning|fail" install.log | head -4
PORT=5099 scale-guinstall >server.log 2>&1 &
pid=$!
py=$(command -v python3.11 || command -v python3)
timeout 90 $py probe.py || { echo "server log:"; tail -3 server.log; }
kill $pid 2>/dev/null; wait $pid 2>/dev/null
if command -v dpkg >/dev/null; then dpkg -r scale-guinstall >/dev/null 2>&1; else rpm -e scale-guinstall >/dev/null 2>&1; fi
if [ -e /usr/lib/scale-guinstall ]; then echo "left after removal: $(find /usr/lib/scale-guinstall -mindepth 1 -maxdepth 1 | tr "\n" " ")"; else echo "removed cleanly"; fi
'

run() {
    local v=${1%%:*} img=${1#*:}
    docker run --rm -i --network none "$img" bash -c "$test_one" _ "$v" <../pass2/proto.tar >"results/$v.$img.log" 2>&1
}
export -f run
export test_one
printf '%s\n' "$@" | xargs -P 4 -n 1 bash -c 'run "$1"' _

bad=0
for t in "$@"; do
    f=results/${t%%:*}.${t#*:}.log
    case ${t##*-} in arm64) want=aarch64 ;; amd64) want=x86_64 ;; *) want=${t##*-} ;; esac
    got=$(sed -n 's/^arch=//p' "$f")
    if [ "$got" != "$want" ]; then echo "ARCH MISMATCH $t: ran on '$got', expected $want"; bad=1; continue; fi
    printf '%-24s %-8s %s | %s | %s\n' "$t" "$got" "$(grep -m1 'install exit' "$f")" \
        "$(grep -m1 'SERVER OK' "$f" | sed 's/.*(Server: \(.*\))/server ok (\1)/' | grep . || echo 'SERVER FAILED')" \
        "$(grep -m1 -E 'removed cleanly|left after' "$f")"
done
exit $bad
