"""Behaviour of functions in Scale-GUInstall.html, run under node with a stub DOM."""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

HTML = (Path(__file__).resolve().parent.parent / "Scale-GUInstall.html").read_text()
NODE = shutil.which("node")
HOSTILE = "<img src=x onerror=alert(1)>"


@pytest.fixture(autouse=True)
def _node_is_required_in_ci():
    if NODE is None:
        if os.environ.get("CI"):
            pytest.fail("node is required to test the page's JavaScript")
        pytest.skip("node is not installed")


def function_source(name):
    match = re.search(rf"^(?:async )?function {name}\(.*?^\}}", HTML, re.M | re.S)
    assert match, f"function {name} not found"
    return match.group(0)


def run_js(script):
    result = subprocess.run([NODE, "-"], input=script, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize("name", ["updateClusterCmdPreview", "updatePostConfigPreview"])
def test_command_previews_escape_what_they_show(name):
    script = f"""
const HOSTILE = {json.dumps(HOSTILE)};
const written = [];
const element = () => ({{
  value: HOSTILE, checked: true, textContent: '', style: {{}},
  classList: {{ contains: () => true }},
  set innerHTML(html) {{ written.push(html); }},
}});
const document = {{ getElementById: element }};
const state = {{ toolkitPath: HOSTILE, nodes: [], nsds: [] }};
{function_source("h")}
{function_source(name)}
{name}();
process.stdout.write(JSON.stringify(written));
"""
    written = run_js(script)

    assert written, "the preview wrote nothing"
    assert not [html for html in written if "<img" in html]


def sse(*messages):
    return "".join(f"data: {json.dumps({'type': kind, 'line': line})}\n\n" for kind, line in messages)


def run_reader(name, stream):
    """Feed one SSE body to a page stream reader; return (ok passed to onDone, lines shown)."""
    call = {
        "streamToTerminal": "streamToTerminal('t', 'u', onDone)",
        "streamToTerminalPost": "streamToTerminalPost('t', 'u', {}, onDone)",
    }[name]
    script = f"""
const shown = [];
let ok = null;
const onDone = value => {{ ok = value; }};
const document = {{ getElementById: () => ({{ scrollIntoView() {{}} }}) }};
const beginActivity = () => {{}}, endActivity = () => {{}};
const appendToTerminal = (id, line) => shown.push(line);
const sseTypeToTerminalType = type => type;
const chunks = [new TextEncoder().encode({json.dumps(stream)})];
const fetch = async () => ({{ ok: true, body: {{ getReader: () => ({{
  read: async () => chunks.length ? {{ done: false, value: chunks.shift() }} : {{ done: true }},
}}) }} }});
{function_source(name)}
{call}.then(() => process.stdout.write(JSON.stringify({{ ok, shown }})));
"""
    result = run_js(script)
    return result["ok"], result["shown"]


@pytest.mark.parametrize("name", ["streamToTerminal", "streamToTerminalPost"])
def test_a_stream_that_ends_early_is_a_failure(name):
    ok, shown = run_reader(name, sse(("info", "$ command"), ("normal", "working")))

    assert ok is False
    assert any("ended before" in line for line in shown)


@pytest.mark.parametrize("name", ["streamToTerminal", "streamToTerminalPost"])
def test_a_completed_stream_is_still_a_success(name):
    ok, shown = run_reader(name, sse(("success", "[OK] done"), ("done", "")))

    assert ok is True
    assert not any("ended before" in line for line in shown)


def test_every_stream_reader_checks_for_the_done_event():
    readers = len(re.findall(r"response\.body\.getReader\(\)|resp\.body\.getReader\(\)|\.body\.getReader\(\)", HTML))

    assert readers >= 3
    assert HTML.count("ended before the operation reported completion") >= readers
