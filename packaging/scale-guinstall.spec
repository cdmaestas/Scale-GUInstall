# The vendored Python packages are private to this one: generate no python3dist()
# Provides/Requires from them, and do not byte-compile them when built on RHEL.
%global __brp_python_bytecompile %{nil}
%global _python_bytecompile_extra 0

Name:           scale-guinstall
Version:        1.0.0
Release:        1%{?dist}
Summary:        IBM Storage Scale Installation Toolkit GUI backend
License:        MIT
URL:            https://github.com/cdmaestas/Scale-GUInstall
BuildArch:      noarch
AutoReqProv:    no

# Python 3.10+ required; on RHEL 8/9 install python3.11 from AppStream:
#   sudo dnf install python3.11
Requires:       (python3 >= 3.10 or python3.11 or python3.12 or python3.13 or python3.14)

%description
Scale GUInstall provides a web-based GUI for the IBM Storage Scale
Installation Toolkit (spectrumscale). This package installs the Flask
backend server that the GUI connects to for live command execution, with its
Python dependencies, so it installs without network access.

Open Scale-GUInstall.html in a browser on your workstation, establish
an SSH tunnel to this node (ssh -L 5001:127.0.0.1:5001 user@this-node),
and the GUI will connect automatically.

%prep
# Nothing to prep — sources are copied in by build-pkg.sh

%install
install -d %{buildroot}/usr/lib/scale-guinstall
install -d %{buildroot}/usr/bin
install -d %{buildroot}/usr/lib/systemd/system
install -d %{buildroot}/usr/share/doc/scale-guinstall
install -d %{buildroot}/usr/share/man/man1
install -d %{buildroot}/etc/profile.d

install -m 0644 %{_sourcedir}/scale-server.py      %{buildroot}/usr/lib/scale-guinstall/scale-server.py
install -m 0644 %{_sourcedir}/Scale-GUInstall.html %{buildroot}/usr/lib/scale-guinstall/Scale-GUInstall.html
install -m 0644 %{_sourcedir}/help.html            %{buildroot}/usr/lib/scale-guinstall/help.html
install -m 0755 %{_sourcedir}/scale-guinstall      %{buildroot}/usr/bin/scale-guinstall
install -m 0644 %{_sourcedir}/scale-guinstall.service %{buildroot}/usr/lib/systemd/system/scale-guinstall.service
install -m 0644 %{_sourcedir}/scale-guinstall-mmfs.sh %{buildroot}/etc/profile.d/scale-guinstall-mmfs.sh
install -m 0755 %{_sourcedir}/enable-ssh-forwarding.sh %{buildroot}/usr/lib/scale-guinstall/enable-ssh-forwarding.sh
install -m 0644 %{_sourcedir}/README.md            %{buildroot}/usr/share/doc/scale-guinstall/README.md
install -m 0644 %{_sourcedir}/CHANGELOG.md         %{buildroot}/usr/share/doc/scale-guinstall/CHANGELOG.md
install -m 0644 %{_sourcedir}/scale-guinstall.1.gz %{buildroot}/usr/share/man/man1/scale-guinstall.1.gz
cp -a %{_sourcedir}/vendor %{buildroot}/usr/lib/scale-guinstall/vendor

%post
# Releases up to 1.3.0 built a virtual environment here with pip. Dependencies
# now ship in the package, so remove it, unless a server is still using it.
VENV=/usr/lib/scale-guinstall/venv
if [ -d "$VENV" ]; then
    if systemctl is-active --quiet scale-guinstall 2>/dev/null; then
        echo "scale-guinstall: the service is still running the previous version from $VENV."
        echo "scale-guinstall: when no install, deploy or upgrade is in progress: systemctl restart scale-guinstall"
    else
        rm -rf "$VENV"
    fi
fi

%preun
# Stop and disable the service before removal. One that will not stop blocks it.
set -e
if [ $1 -eq 0 ]; then
    if systemctl is-active --quiet scale-guinstall 2>/dev/null; then
        systemctl stop scale-guinstall
    fi
    if systemctl is-enabled --quiet scale-guinstall 2>/dev/null; then
        systemctl disable scale-guinstall
    fi
    # Left by releases up to 1.3.0. Removed before rpm removes the files, so
    # that the directory is empty by then.
    rm -rf /usr/lib/scale-guinstall/venv
fi

%files
%dir /usr/lib/scale-guinstall
/usr/lib/scale-guinstall/vendor
/usr/lib/scale-guinstall/scale-server.py
/usr/lib/scale-guinstall/Scale-GUInstall.html
/usr/lib/scale-guinstall/help.html
/usr/bin/scale-guinstall
/usr/lib/systemd/system/scale-guinstall.service
/etc/profile.d/scale-guinstall-mmfs.sh
/usr/lib/scale-guinstall/enable-ssh-forwarding.sh
%doc /usr/share/doc/scale-guinstall/README.md
%doc /usr/share/doc/scale-guinstall/CHANGELOG.md
%{_mandir}/man1/scale-guinstall.1.gz

%changelog
* Thu Jun 19 2026 cdmaestas <12300246+cdmaestas@users.noreply.github.com> - 1.0.0-1
- Initial package release
