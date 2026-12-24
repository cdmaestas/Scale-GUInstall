"""build-pkg.sh must fail, not skip quietly, when it cannot build what was asked."""
import shutil
import subprocess
from pathlib import Path

import pytest

BUILD = Path(__file__).resolve().parent.parent / "packaging" / "build-pkg.sh"


@pytest.fixture
def bare_path(tmp_path):
    """A PATH with a shell but no rpmbuild or dpkg-deb, so nothing can be built."""
    for tool in ("bash", "dirname"):
        (tmp_path / tool).symlink_to(shutil.which(tool))
    return tmp_path


@pytest.mark.parametrize(("args", "message"), [
    (["--rpm"], "rpmbuild not found"),
    (["--deb"], "dpkg-deb not found"),
    ([], "neither rpmbuild nor dpkg-deb"),
    (["--dbe"], "unknown argument"),
])
def test_build_fails_loudly(bare_path, args, message):
    result = subprocess.run(
        [str(bare_path / "bash"), str(BUILD), *args],
        env={"PATH": str(bare_path)}, capture_output=True, text=True, timeout=60,
    )

    assert result.returncode != 0
    assert message in result.stderr
