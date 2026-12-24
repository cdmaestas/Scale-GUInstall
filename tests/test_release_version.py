"""Release plumbing: packaging/set-version.sh stamps a tag into the packaging
files, and the release notes may only name files that were actually built."""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def pkg(tmp_path):
    ignore = shutil.ignore_patterns(".stage", ".rpmbuild", ".deb")
    shutil.copytree(ROOT / "packaging", tmp_path / "packaging", ignore=ignore)
    return tmp_path / "packaging"


def stamp(pkg, tag):
    return subprocess.run(["bash", str(pkg / "set-version.sh"), tag], capture_output=True, text=True)


@pytest.mark.parametrize(
    ("tag", "expected"),
    [("1.4.0", "1.4.0"), ("1.4.0-rc.1", "1.4.0~rc.1"), ("1.4.0-beta", "1.4.0~beta")],
)
def test_prerelease_versions_use_a_tilde_everywhere(pkg, tag, expected):
    result = stamp(pkg, tag)

    assert result.returncode == 0, result.stderr
    assert result.stdout == expected + "\n"
    assert f"Version:        {expected}\n" in (pkg / "scale-guinstall.spec").read_text()
    assert f"Version: {expected}\n" in (pkg / "debian/control").read_text()
    assert (pkg / "debian/changelog").read_text().startswith(f"scale-guinstall ({expected}-1) ")
    assert f'VERSION="{expected}"\n' in (pkg / "build-pkg.sh").read_text()
    assert os.access(pkg / "build-pkg.sh", os.X_OK)


@pytest.mark.parametrize("bad", ["v1.4.0", "1.4", "1.4.0-rc-1", "1.4.0~rc1", "1.4.0 ; x", ""])
def test_unexpected_tags_are_rejected_without_touching_files(pkg, bad):
    before = (pkg / "debian/control").read_text()

    assert stamp(pkg, bad).returncode != 0
    assert (pkg / "debian/control").read_text() == before


def test_a_missing_version_line_is_an_error(pkg):
    (pkg / "debian/control").write_text("Package: scale-guinstall\n")

    result = stamp(pkg, "1.4.0")

    assert result.returncode != 0
    assert "could not stamp" in result.stderr


def release_body(tmp_path, tag, files):
    (tmp_path / "dist").mkdir()
    for name in files:
        (tmp_path / "dist" / name).write_text("")
    env = {**os.environ, "VERSION": tag, "RELEASE_BODY": str(tmp_path / "body.md")}
    return subprocess.run(
        [sys.executable, str(ROOT / ".github/scripts/build_release_body.py")],
        cwd=tmp_path, env=env, capture_output=True, text=True,
    )


def test_release_notes_name_the_built_files(tmp_path):
    names = ["scale-guinstall-1.4.0-rc.1-1.noarch.rpm", "scale-guinstall_1.4.0-rc.1-1_all.deb"]

    result = release_body(tmp_path, "1.4.0-rc.1", names)

    assert result.returncode == 0, result.stderr
    body = (tmp_path / "body.md").read_text()
    assert all(name in body for name in names)


def test_release_notes_fail_if_they_would_name_a_missing_file(tmp_path):
    result = release_body(
        tmp_path, "1.4.0-rc.1",
        ["scale-guinstall-1.4.0~rc.1-1.noarch.rpm", "scale-guinstall_1.4.0~rc.1-1_all.deb"],
    )

    assert result.returncode != 0
    assert "not in dist/" in result.stderr
    assert not (tmp_path / "body.md").exists()


def test_no_secret_is_interpolated_into_a_workflow_script():
    """A `${{ secrets.X }}` may only appear as the value of a mapping key
    (env:/with:), never inside a run: script."""
    mapping = re.compile(r"^\s*[A-Za-z_][A-Za-z0-9_-]*:\s*\$\{\{\s*secrets\.\w+\s*\}\}\s*$")
    offenders = [
        f"{path.name}:{number}: {line.strip()}"
        for path in sorted((ROOT / ".github/workflows").glob("*.yml"))
        for number, line in enumerate(path.read_text().splitlines(), 1)
        if "secrets." in line and not mapping.match(line)
    ]

    assert not offenders


def test_the_man_page_is_stamped_with_the_version(pkg):
    assert stamp(pkg, "1.4.0-rc.1").returncode == 0

    title = (pkg / "scale-guinstall.1").read_text().splitlines()[0]
    assert '"1.4.0~rc.1"' in title


def test_release_steps_with_a_pipeline_fail_when_any_part_fails():
    """GitHub's default shell is "bash -e": without pipefail, a failing command
    on the left of a pipe goes unnoticed. "shell: bash" turns pipefail on."""
    steps = (ROOT / ".github/workflows/release.yml").read_text().split("\n      - ")
    piped = [step for step in steps if "| while" in step]

    assert piped, "no piped step found"
    assert all("shell: bash" in step for step in piped)
