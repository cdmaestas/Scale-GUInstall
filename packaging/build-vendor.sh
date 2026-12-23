#!/usr/bin/env bash
# Unpack the backend's Python dependencies into a directory, for packaging.
#
# Usage: build-vendor.sh <dest-dir>
#
# Installs exactly what requirements.lock names, hash-checked. The packages are
# noarch, so a compiled file in the result is an error.
# Needs network access and a Python 3.10+ with its venv module.
set -euo pipefail

fail() { echo "ERROR: $*" >&2; exit 1; }

[[ $# -eq 1 ]] || { echo "usage: $0 <dest-dir>" >&2; exit 2; }
dest=$1
[[ ! -e "$dest" ]] || fail "$dest already exists"
pkg=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

# The locked versions need 3.10+, and "python3" is 3.9 on RHEL 9.
python=""
for candidate in python3 python3.14 python3.13 python3.12 python3.11 python3.10; do
    if command -v "$candidate" >/dev/null 2>&1 \
        && "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 10))'; then
        python=$candidate
        break
    fi
done
[[ -n "$python" ]] || fail "building needs Python 3.10+ (RHEL 8/9: dnf install python3.11)"

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
"$python" -m venv "$tmp/venv"
pip=("$tmp/venv/bin/pip" --disable-pip-version-check --no-cache-dir)

"${pip[@]}" install --quiet --require-hashes -r "$pkg/requirements-build.lock"
# CC=false: MarkupSafe falls back to its pure-Python implementation when its
# speedups cannot be compiled. --no-build-isolation keeps the build on the
# pinned setuptools above instead of fetching an unpinned one.
CC=false "${pip[@]}" install --quiet --require-hashes --no-deps --no-compile \
    --no-build-isolation --no-binary markupsafe --target "$dest" -r "$pkg/requirements.lock"

rm -rf "${dest:?}/bin"    # console scripts, with a shebang into the temp venv

compiled=$(find "$dest" \( -name '*.so' -o -name '*.pyd' -o -name '*.pyc' \))
[[ -z "$compiled" ]] || fail "compiled files in the vendored dependencies: $compiled"

find "$dest" -type d -exec chmod 0755 {} +
find "$dest" -type f -exec chmod 0644 {} +
