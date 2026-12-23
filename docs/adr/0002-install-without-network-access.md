# 2. Install without network access

**Status:** Accepted: option A2 (2026-12-23). Implemented.

## Context

The RPM `%post` and DEB `postinst` create a virtual environment and `pip install` Flask and waitress from PyPI. Installer nodes are often air-gapped. Both formats were installed with networking disabled ([evidence](0002-offline-install-evidence/)):

| Format | What happened |
|---|---|
| RPM (AlmaLinux 9) | `dnf` exits 0 and prints `Complete!`; the script claims Flask and waitress were installed; the server dies with `ModuleNotFoundError: flask` |
| DEB (Debian 13, Ubuntu 24.04) | `dpkg` exits 1 and leaves the package `half-configured`; same error on start |

A failing `%post` cannot make an RPM install fail: a script that only does `exit 1` still leaves both `rpm -i` and `dnf install` exiting 0. **Any design that does fallible work at install time cannot fail loudly on RPM.**

### Constraints found

- The app imports only `Flask`, `Response`, `jsonify`, `request` and `stream_with_context`, and renders no templates.
- Every dependency publishes a pure-Python wheel except MarkupSafe. MarkupSafe 3.0.4 has glibc wheels for x86_64, aarch64 and ppc64le (CPython 3.9 to 3.15) and **none for s390x**. Its source package builds a pure-Python wheel when no compiler is available (`CC=/bin/false`), using the pure implementation it already ships as a fallback. So the package can stay `noarch`.
- Distro packages:

  | Distro | Python | Flask | waitress | Meets `flask>=3`, `waitress>=3` | Test suite (267) with them |
  |---|---|---|---|---|---|
  | RHEL 9 (AlmaLinux 9 + EPEL) | 3.9 | 2.0.3 | 1.4.4 | no | 4 fail: the app needs 3.10+, and there is no `python3.11-flask` |
  | RHEL 10 (AlmaLinux 10 + EPEL) | 3.12 | 3.1.2 | 3.0.1 | yes | pass |
  | Ubuntu 22.04 | 3.10 | 2.0.1 | 1.4.4 | no | pass |
  | Ubuntu 24.04 | 3.12 | 3.0.2 | 2.1.2 | waitress no | pass |
  | Ubuntu 26.04 | 3.14 | 3.1.3 | 3.0.2 | yes | pass |
  | Debian 12 | 3.11 | 2.2.2 | 2.1.2 | no | pass |
  | Debian 13 | 3.13 | 3.1.1 | 3.0.2 | yes | pass |

## Options

Each was prototyped as a package and installed with networking disabled, then started, called (`/api/ping` with the page's token) and removed.

- **A1. Wheels in the package.** The maintainer script creates the venv and runs `pip install --no-index` from the bundled wheels.
- **A2. Dependencies unpacked into the package** at build time (`/usr/lib/scale-guinstall/vendor`). The wrapper picks a Python 3.10+ and sets `PYTHONPATH`. No maintainer script work at all.
- **B. Separate wheel bundle** plus a documented `pip install --no-index` command.
- **C. Distro packages** declared as dependencies.

| | A1 | A2 | B | C |
|---|---|---|---|---|
| Offline install | one file | one file | two files, two steps | one file, if the node's mirrors carry the dependencies |
| Work at install time | venv and pip | none | venv, then a manual pip | none |
| Failure is loud on RPM | no | nothing to fail | no: installs without a working server until step two | yes, dependency resolution fails |
| Survives an OS Python upgrade | no, the venv is tied to one interpreter | yes | no | yes |
| RHEL 8 and 9 | yes | yes | yes | **no** |
| Extra dependencies | `python3-venv` on DEB | none | `python3-venv` on DEB | Flask and waitress; EPEL on RHEL 10 |
| Prototype size (RPM) | 787 KB | 739 KB | 114 KB + 669 KB bundle | 114 KB |
| Who ships dependency security fixes | this project | this project | this project | the distro |

## Decision

**A2.**

- It is the only option that installs from one file on every distro tried, including RHEL 8 and 9, where C is not possible.
- It removes install-time work, so there is no step that can fail quietly. That is the only way to get loud failures on RPM.
- It drops the `python3-venv` and `pip` requirements.
- The package stays `noarch`: the build fails if any compiled file ends up in `vendor/`.

The cost is that dependency security fixes need a new release from this project. To keep that visible: pin versions with hashes in `packaging/requirements.lock`, run `pip-audit` against that file in CI, and build only from it.

C is worth revisiting if RHEL 9 and Ubuntu below 26.04 stop mattering. Mixing C on some distros with A2 on others would double the test matrix.

## Implementation

- `packaging/requirements.lock` pins the eight dependencies with hashes; `requirements-build.lock` pins the `setuptools` that builds MarkupSafe from source.
- `packaging/build-vendor.sh` unpacks them at build time and fails on any compiled file. Building needs network access and Python 3.10+.
- The server adds `vendor/` to its own `sys.path`. The prototype used `PYTHONPATH`, which was rejected: the backend runs `ansible --version` as a direct child, which would have imported the bundled `jinja2`.
- The wrapper picks a system Python 3.10+. `%post` and `postinst` run no `pip`; they only remove the `venv/` left by 1.3.0 and earlier, and leave it alone, with a message, while the service is running.
- CI installs both formats with networking disabled (`packaging/test-offline-install.sh`): a fresh install, an upgrade from 1.3.0 in its broken state, and an upgrade under a running service.

The implementation passed those three on Ubuntu 22.04 and 24.04, Debian 13 and AlmaLinux 8, 9 and 10 (aarch64), and on Ubuntu 24.04 and AlmaLinux 9 on x86_64, ppc64le and s390x (emulated). An upgrade from a 1.3.0 that had installed successfully also worked on Ubuntu 24.04 and AlmaLinux 9.

## What was tested with the prototypes

Offline installs (`docker run --network none`). aarch64 is native; x86_64, ppc64le and s390x are QEMU emulation. Each run records `uname -m` ([matrix](0002-offline-install-evidence/offline-install-matrix.txt)).

| Environment | Architectures | A1 | A2 | B | C |
|---|---|---|---|---|---|
| RHEL 8 (AlmaLinux 8, `python3.11`) | x86_64, aarch64 | not run | pass | not run | not possible |
| RHEL 9 (AlmaLinux 9, `python3.11`) | x86_64, ppc64le, s390x, aarch64 | pass | pass | pass (aarch64 only) | not possible |
| RHEL 10 (AlmaLinux 10) | aarch64 | not run | pass | not run | pass |
| Ubuntu 24.04 | x86_64, ppc64le, s390x, aarch64 | pass | pass | pass (aarch64, s390x) | pass |
| Ubuntu 22.04, 26.04, Debian 12 | aarch64 | not run | pass | not run | pass |
| Debian 13 | aarch64 | pass | pass | not run | pass |

A1 and B leave `venv/` behind on removal only because the prototypes have no removal script.

The prototype and test scripts are in the [evidence folder](0002-offline-install-evidence/). They are throwaway and not part of the build.

Not tested at any stage: real RHEL (AlmaLinux stood in), SLES, real ppc64le or s390x hardware, a running systemd service (it was simulated), FIPS mode, or a real cluster.
