"""An installed server imports its dependencies from ./vendor without exporting
that to child processes (ansible would otherwise import our jinja2)."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

SERVER = Path(__file__).resolve().parent.parent / "scale-server.py"

LOAD = """
import importlib.util, json, os, sys
spec = importlib.util.spec_from_file_location("scale_server", sys.argv[1])
spec.loader.exec_module(importlib.util.module_from_spec(spec))
print(json.dumps({"first": sys.path[0], "no_bytecode": sys.dont_write_bytecode,
                  "pythonpath": os.environ.get("PYTHONPATH")}))
"""


def load(tmp_path, with_vendor):
    shutil.copy(SERVER, tmp_path / "scale-server.py")
    if with_vendor:
        (tmp_path / "vendor").mkdir()
    env = {"PATH": "/usr/bin:/bin"}
    out = subprocess.run(
        [sys.executable, "-c", LOAD, str(tmp_path / "scale-server.py")],
        check=True, capture_output=True, text=True, env=env,
    ).stdout
    return json.loads(out)


def test_vendor_directory_comes_first_and_is_not_exported(tmp_path):
    state = load(tmp_path, with_vendor=True)

    assert state["first"] == str((tmp_path / "vendor").resolve())
    assert state["no_bytecode"] is True
    assert state["pythonpath"] is None


def test_a_source_checkout_is_left_alone(tmp_path):
    state = load(tmp_path, with_vendor=False)

    assert "vendor" not in state["first"]
    assert state["no_bytecode"] is False
