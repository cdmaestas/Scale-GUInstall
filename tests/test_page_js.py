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


@pytest.mark.parametrize("name", ["streamToTerminal", "streamToTerminalPost"])
def test_a_command_refused_as_busy_is_a_failure(name):
    ok, shown = run_reader(name, sse(("busy", "[BUSY] Another operation"), ("done", "")))

    assert ok is False
    assert shown == ["[BUSY] Another operation"]


def populate(stream, dry_run=False):
    """Press Populate while the panel still shows an earlier success; the backend answers with `stream`."""
    return run_js(f"""
const elements = {{
  'pop-node': {{ value: 'n1' }}, 'pop-skip-nsd': {{ checked: false }}, 'pop-overwrite': {{ checked: true }},
  'pop-results': {{ style: {{ display: 'block' }} }},
}};
const document = {{ getElementById: id => elements[id] ?? {{ scrollIntoView() {{}} }} }};
const beginActivity = () => {{}}, endActivity = () => {{}}, updatePopulatePreview = () => {{}};
const appendToTerminal = () => {{}}, sseTypeToTerminalType = type => type;
const getBackendUrl = () => 'http://backend';
const state = {{ dryRun: {json.dumps(dry_run)}, toolkitPath: '/tk' }};
const sent = [], button = {{ disabled: false }};
const chunks = [new TextEncoder().encode({json.dumps(stream)})];
const fetch = async (url, options) => {{
  if (url.endsWith('/api/ping')) return {{ ok: true }};
  sent.push(JSON.parse(options.body));
  return {{ ok: true, body: {{ getReader: () => ({{
    read: async () => chunks.length ? {{ done: false, value: chunks.shift() }} : {{ done: true }},
  }}) }} }};
}};
{function_source("streamToTerminalPost")}
{function_source("populateCluster")}
populateCluster(button).then(() => process.stdout.write(JSON.stringify({{
  sent, panel: elements['pop-results'].style.display, disabled: button.disabled,
}})));
""")


def test_populate_runs_for_real_and_then_shows_the_result():
    page = populate(sse(("success", "[OK]"), ("done", "")))

    assert page["sent"] == [{"toolkit": "/tk", "node": "n1", "skip_nsd": False, "overwrite": True, "dry_run": False}]
    assert page["panel"] == "block"
    assert page["disabled"] is False


@pytest.mark.parametrize(
    "stream",
    [
        sse(("error", "[ERROR] Toolkit not usable"), ("done", "")),
        sse(("busy", "[BUSY] Another operation"), ("done", "")),
        sse(("normal", "importing")),
    ],
    ids=["error", "busy", "cut-off"],
)
def test_populate_shows_no_success_panel_unless_it_succeeded(stream):
    page = populate(stream)

    assert page["panel"] == "none"
    assert page["disabled"] is False


def test_a_dry_run_populate_sends_nothing_and_shows_no_success():
    page = populate("", dry_run=True)

    assert page["sent"] == []
    assert page["panel"] == "none"


def test_every_stream_reader_checks_for_the_done_event():
    readers = len(re.findall(r"response\.body\.getReader\(\)|resp\.body\.getReader\(\)|\.body\.getReader\(\)", HTML))

    assert readers >= 3
    assert HTML.count("ended before the operation reported completion") >= readers


def import_config(file_text, live_before):
    """Run the page's own import on one file; return what the page then says and does."""
    script = f"""
const elements = {{}};
const element = id => elements[id] ??= {{
  style: {{}}, textContent: '', title: '',
  classList: {{ toggle(name, on) {{ this[name] = on; }} }},
}};
let input;
const document = {{
  getElementById: element,
  querySelectorAll: () => [],
  createElement: () => (input = {{ click() {{}} }}),
}};
class FileReader {{ readAsText(text) {{ this.onload({{ target: {{ result: text }} }}); }} }}
const alerts = [];
const alert = text => alerts.push(text);
const updateNodeDisplay = () => {{}}, updateNSDDisplay = () => {{}}, updateAllPreviews = () => {{}};
const state = {{ dryRun: true, nodes: [] }};
{function_source("setDryRunState")}
{function_source("importConfig")}
setDryRunState({json.dumps(not live_before)});
importConfig();
input.onchange({{ target: {{ files: [{json.dumps(file_text)}] }} }});
process.stdout.write(JSON.stringify({{
  dryRun: state.dryRun, nodes: state.nodes, alerts,
  header: element('header-dry-run-label').textContent,
  banner: element('dryrun-banner').style.display,
}}));
"""
    return run_js(script)


@pytest.mark.parametrize("live_before", [False, True])
@pytest.mark.parametrize("exported", [{"dryRun": False}, {"dryRun": True}, {}])
def test_importing_a_config_never_goes_live(exported, live_before):
    page = import_config(json.dumps({"nodes": ["n1"], **exported}), live_before)

    assert page["nodes"] == ["n1"]
    assert page["dryRun"] is True
    assert page["header"] == "Dry Run"
    assert page["banner"] == "flex"


@pytest.mark.parametrize("live_before", [False, True])
def test_a_rejected_import_leaves_the_mode_as_shown(live_before):
    page = import_config("not json", live_before)

    assert page["alerts"] == ["Invalid configuration file"]
    assert page["dryRun"] is not live_before
    assert page["header"] == ("LIVE" if live_before else "Dry Run")


def test_an_exported_config_does_not_carry_the_mode():
    exported = run_js(f"""
let link;
const document = {{ createElement: () => (link = {{ click() {{}} }}) }};
const state = {{ dryRun: false, nodes: ['n1'] }};
{function_source("exportConfig")}
exportConfig();
process.stdout.write(decodeURIComponent(link.href.split(',').slice(1).join(',')));
""")

    assert exported == {"nodes": ["n1"]}


def run_check(phase, stream, dry_run=False, http_ok=True):
    """Press one button on the Pre/Post Checks page; the backend answers with `stream`."""
    checks = re.search(r"^const CHECKS = \{.*?^\};", HTML, re.M | re.S).group(0)
    return run_js(f"""
const shown = [], requests = [];
const elements = {{ 'checks-skip-ssh': {{ checked: true }} }};
const button = {{ disabled: false }};
const document = {{
  getElementById: id => elements[id] ??= {{ style: {{}}, scrollIntoView() {{}} }},
  querySelectorAll: () => [button],
}};
const beginActivity = () => {{}}, endActivity = () => {{}};
const appendToTerminal = (id, line) => shown.push(line);
const sseTypeToTerminalType = type => type;
const getBackendUrl = () => 'http://backend';
const state = {{ dryRun: {json.dumps(dry_run)}, toolkitPath: '/tk' }};
const chunks = [new TextEncoder().encode({json.dumps(stream)})];
const fetch = async url => {{
  requests.push(url);
  return {{ ok: {json.dumps(http_ok)}, status: 401, body: {{ getReader: () => ({{
    read: async () => chunks.length ? {{ done: false, value: chunks.shift() }} : {{ done: true }},
  }}) }} }};
}};
{function_source("streamToTerminal")}
{checks}
{function_source("showCheckResult")}
{function_source("runCheck")}
runCheck({json.dumps(phase)}).then(() => process.stdout.write(JSON.stringify({{
  shown, requests, disabled: button.disabled,
  result: elements['checks-result'].textContent, color: elements['checks-result'].style.color,
}})));
""")


CHECK_PHASES = re.findall(r"onclick=\"runCheck\('([\w-]+)'\)\"", HTML)


@pytest.mark.parametrize("phase", CHECK_PHASES)
def test_a_check_asks_the_backend_to_run_it_for_real(phase):
    page = run_check(phase, sse(("success", "[OK]"), ("done", "")))

    assert len(page["requests"]) == 1
    assert f"phase={phase}&" in page["requests"][0]
    assert "dry_run=false" in page["requests"][0]
    assert ": passed" in page["result"] and "success" in page["color"]


def test_the_checks_page_offers_only_phases_the_server_knows(ss):
    assert len(CHECK_PHASES) == 6
    assert set(CHECK_PHASES) <= set(ss.PHASE_CMDS)


@pytest.mark.parametrize(
    ("stream", "http_ok", "expected"),
    [
        (sse(("error", "[ERROR] exited with code 1."), ("done", "")), True, "failed"),
        (sse(("normal", "checking")), True, "failed"),
        ("", False, "failed"),
        (sse(("busy", "[BUSY] Another operation"), ("done", "")), True, "not run"),
    ],
    ids=["toolkit-failed", "stream-cut-off", "http-error", "busy"],
)
def test_a_check_that_did_not_pass_never_says_so(stream, http_ok, expected):
    page = run_check("postcheck-install", stream, http_ok=http_ok)

    assert expected in page["result"]
    assert "passed" not in page["result"]
    assert page["disabled"] is False


def test_a_dry_run_check_says_nothing_was_checked():
    page = run_check("precheck-install", "", dry_run=True)

    assert page["requests"] == []
    assert "not run" in page["result"]


def test_the_page_contains_no_ready_made_check_results():
    assert not re.findall(r"\[PASS\]|\d+ PASS\b", HTML)
