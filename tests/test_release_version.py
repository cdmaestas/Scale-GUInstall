"""Release plumbing: packaging/set-version.sh stamps a tag into the packaging
files, and the release notes may only name files that were actually built."""
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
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


FAKE_GH = """#!/usr/bin/env python3
import json, os, subprocess, sys
args, releases = sys.argv[1:], json.loads(os.environ["FAKE_RELEASES"])
if args[:2] == ["release", "list"]:
    if "--exclude-pre-releases" in args:
        releases = [r for r in releases if not r["isPrerelease"]]
    query = args[args.index("--jq") + 1]
    subprocess.run(["jq", "-r", query], input=json.dumps(releases), text=True, check=True)
elif args[:2] == ["release", "delete"]:
    with open(os.environ["DELETED"], "a") as log:
        print(args[2], file=log)
else:
    sys.exit(f"unexpected gh call: {args}")
"""


def run_cleanup(tmp_path, tags):
    """Run the workflow's own cleanup script against a fake `gh` holding `tags`
    (oldest first) and return the tags it deleted."""
    if shutil.which("jq") is None:
        if os.environ.get("CI"):
            pytest.fail("jq is required to test the release cleanup step")
        pytest.skip("jq is not installed")
    workflow = (ROOT / ".github/workflows/release.yml").read_text()
    step = workflow[workflow.index("      - name: Delete old releases"):]
    script = textwrap.dedent(step[step.index("run: |\n") + len("run: |\n"):])
    gh = tmp_path / "gh"
    gh.write_text(FAKE_GH)
    gh.chmod(0o755)
    releases = [
        {"tagName": tag, "createdAt": f"2026-01-{day:02d}T00:00:00Z", "isPrerelease": "-" in tag}
        for day, tag in enumerate(tags, 1)
    ]
    env = {
        **os.environ,
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "FAKE_RELEASES": json.dumps(releases),
        "DELETED": str(tmp_path / "deleted"),
        "GITHUB_REPOSITORY": "example/repo",
    }
    subprocess.run(["bash", "-eo", "pipefail", "-c", script], env=env, check=True, capture_output=True, timeout=60)
    deleted = tmp_path / "deleted"
    return deleted.read_text().split() if deleted.exists() else []


THREE = ["v1.1.0", "v1.2.0", "v1.3.0"]


def test_release_candidates_do_not_push_out_releases(tmp_path):
    assert run_cleanup(tmp_path, [*THREE, "v1.4.0-rc.1", "v1.4.0-rc.2"]) == []


def test_only_the_oldest_release_beyond_three_is_deleted(tmp_path):
    """Release candidates are never deleted by the cleanup."""
    assert run_cleanup(tmp_path, [*THREE, "v1.4.0-rc.1", "v1.4.0"]) == ["v1.1.0"]
