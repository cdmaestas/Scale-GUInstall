# Throwaway builder for the offline-install prototypes. Runs with network access.
#   A1 wheels in the package, installed into a venv by the maintainer script
#   A2 pure-Python dependencies unpacked into the package at build time
#   B  like A1, but the wheels ship as a separate tarball
#   C  distro packages for the dependencies
set -euo pipefail
cd /work && tar xf -
pins="flask==3.1.3 werkzeug==3.1.9 jinja2==3.1.6 markupsafe==3.0.4 click==8.5.1 blinker==1.9.0 itsdangerous==2.2.0 waitress==3.0.2"
P=/tmp/proto; mkdir -p $P/out $P/wheels
# MarkupSafe has no pure wheel on PyPI: build one from the sdist with no compiler.
CC=/bin/false pip wheel -q --no-deps --no-binary markupsafe -w $P/wheels $pins >&2
ls $P/wheels >&2
ls $P/wheels/*.whl | grep -v -- '-none-any.whl' && { echo "a wheel is not pure" >&2; exit 1; }
pip install -q --no-deps --no-index --find-links $P/wheels --target $P/vendor $pins >&2
rm -rf $P/vendor/bin; find $P/vendor -name __pycache__ -prune -exec rm -rf {} +
[ -z "$(find $P/vendor -name '*.so')" ] || { echo "compiled files in vendor" >&2; exit 1; }
cp /work/LICENSE* $P/ 2>/dev/null || true

find_py='PY=; for c in python3.14 python3.13 python3.12 python3.11 python3.10 python3; do if command -v $c >/dev/null && $c -c "import sys; sys.exit(sys.version_info < (3, 10))"; then PY=$c; break; fi; done; [ -n "$PY" ] || { echo "no python 3.10+" >&2; exit 1; }'
for v in A1 A2 B C; do
  R=$P/$v/root; D=$R/usr/lib/scale-guinstall; mkdir -p $D $R/usr/bin
  cp scale-server.py Scale-GUInstall.html help.html $D/
  post=:
  case $v in
    A1) cp -r $P/wheels $D/wheels ;;
    A2) cp -r $P/vendor $D/vendor ;;
  esac
  case $v in
    A1) post="set -e; $find_py; \$PY -m venv /usr/lib/scale-guinstall/venv; /usr/lib/scale-guinstall/venv/bin/pip install -q --no-index --find-links /usr/lib/scale-guinstall/wheels flask waitress" ;;
    B)  post="set -e; $find_py; \$PY -m venv /usr/lib/scale-guinstall/venv" ;;
  esac
  case $v in
    A1|B) run='exec /usr/lib/scale-guinstall/venv/bin/python3 /usr/lib/scale-guinstall/scale-server.py' ;;
    A2)   run="$find_py"$'\n''PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/usr/lib/scale-guinstall/vendor exec $PY /usr/lib/scale-guinstall/scale-server.py' ;;
    C)    run="$find_py"$'\n''PYTHONDONTWRITEBYTECODE=1 exec $PY /usr/lib/scale-guinstall/scale-server.py' ;;
  esac
  printf '#!/usr/bin/env bash\nset -euo pipefail\n%s\n' "$run" >$R/usr/bin/scale-guinstall; chmod 755 $R/usr/bin/scale-guinstall

  rreq=""; dreq="python3"
  [ $v = C ] && { rreq="Requires: python3-flask, python3-waitress"; dreq="python3, python3-flask, python3-waitress"; }
  case $v in A1|B) dreq="python3, python3-venv" ;; esac
  cat >$P/$v.spec <<SPEC
Name: scale-guinstall
Version: 0
Release: $v
Summary: prototype
License: MIT
BuildArch: noarch
AutoReqProv: no
Requires: (python3 >= 3.10 or python3.11 or python3.12 or python3.13 or python3.14)
$rreq
%description
prototype
%install
cp -a $R/. %{buildroot}/
%post
$post
%files
/usr/lib/scale-guinstall
/usr/bin/scale-guinstall
SPEC
  rpmbuild --quiet --define "_topdir $P/$v/rpmbuild" -bb $P/$v.spec >&2
  cp $P/$v/rpmbuild/RPMS/noarch/*.rpm $P/out/$v.rpm
  mkdir -p $R/DEBIAN
  printf 'Package: scale-guinstall\nVersion: 0-%s\nArchitecture: all\nDepends: %s\nMaintainer: proto <p@example.invalid>\nDescription: prototype\n' $v "$dreq" >$R/DEBIAN/control
  printf '#!/bin/sh\n%s\n' "$post" >$R/DEBIAN/postinst; chmod 755 $R/DEBIAN/postinst
  dpkg-deb -Zgzip --root-owner-group --build $R $P/out/$v.deb >/dev/null
done
tar czf $P/out/B-wheels.tar.gz -C $P wheels
cp probe.py $P/out/ 2>/dev/null || true
du -sh $P/wheels $P/vendor >&2; ls -l $P/out >&2
tar cf - -C $P/out .
