"""Regressions from the post-1.3.0 hardening review."""
import pytest

APPLY = "/api/stream/apply-cluster-config"
PROFILED = "/api/stream/postconfig/profiled"
TOOLKIT = "/tmp/spectrumscale"


@pytest.fixture(autouse=True)
def _reset_operation_state(ss):
    ss._current_operation = None
    yield
    ss._current_operation = None


@pytest.fixture
def toolkit(monkeypatch, ss):
    monkeypatch.setattr(ss, "_sudo_isfile", lambda path: True)


def fake_commands(monkeypatch, ss, failing=()):
    """Replace command execution; commands containing a word in `failing` exit 1."""
    commands = []

    def fake(cmd, **kwargs):
        commands.append(cmd)
        yield ss.sse("normal", "running")
        return 1 if any(word in cmd for word in failing) else 0

    monkeypatch.setattr(ss, "stream_process", fake)
    return commands


def post(ss, path, body):
    client = ss.app.test_client()
    return client.post(path, headers={"X-Scale-Token": ss._AUTH_TOKEN}, json=body).get_data(as_text=True)


def apply_body(**extra):
    return {"toolkit": TOOLKIT, "gpfs_flags": [{"flag": "-c", "value": "demo"}], "dry_run": False, **extra}


# ── apply-cluster-config must not report success for a failed step ──────────


@pytest.mark.parametrize("step", ["gpfs", "callhome", "perfmon", "fileauditlogging", "grafanabridge"])
def test_a_failed_step_marks_the_operation_as_error(ss, monkeypatch, toolkit, step):
    commands = fake_commands(monkeypatch, ss, failing=(step,))

    body = post(ss, APPLY, apply_body(grafana_bridge=True))

    assert ss._current_operation["status"] == "error"
    assert "finished with failures" in body
    assert any("grafanabridge" in cmd for cmd in commands), "later steps still run"


def test_a_rejected_log_filesystem_marks_the_operation_as_error(ss, monkeypatch, toolkit):
    fake_commands(monkeypatch, ss)

    post(ss, APPLY, apply_body(fileaudit=True, fileaudit_fs="bad name"))

    assert ss._current_operation["status"] == "error"


def test_a_clean_run_still_marks_the_operation_as_success(ss, monkeypatch, toolkit):
    fake_commands(monkeypatch, ss)

    body = post(ss, APPLY, apply_body(grafana_bridge=False))

    assert ss._current_operation["status"] == "success"
    assert "finished with failures" not in body


# ── a caller that does not mention Grafana Bridge must not disable it ───────


def test_grafana_bridge_is_left_alone_when_the_caller_does_not_say(ss, monkeypatch, toolkit):
    commands = fake_commands(monkeypatch, ss)

    post(ss, APPLY, apply_body())

    assert not any("grafanabridge" in cmd for cmd in commands)


@pytest.mark.parametrize(("wanted", "verb"), [(True, "enable"), (False, "disable")])
def test_grafana_bridge_is_applied_when_the_caller_says(ss, monkeypatch, toolkit, wanted, verb):
    commands = fake_commands(monkeypatch, ss)

    post(ss, APPLY, apply_body(grafana_bridge=wanted))

    assert ["grafanabridge", verb] in [cmd[-2:] for cmd in commands]


# ── sudo's secure_path on cluster nodes ─────────────────────────────────────


@pytest.mark.parametrize("binpath", [
    ".", "bin", "/usr/lpp/mmfs/bin:.", "/usr/lpp/mmfs/bin:", "/tmp/x", "/var/tmp/x",
    "/dev/shm/x", "/home/user/bin", "/usr/lpp/../../tmp", "//tmp/x",
])
def test_profiled_refuses_directories_that_would_poison_sudo(ss, monkeypatch, binpath):
    commands = fake_commands(monkeypatch, ss)

    body = post(ss, PROFILED, {"nodes": ["node1"], "binpath": binpath, "dry_run": False})

    assert "Invalid binpath" in body
    assert commands == []


@pytest.mark.parametrize("binpath", ["/usr/lpp/mmfs/bin", "/usr/lpp/mmfs/bin:/opt/tools/bin/"])
def test_profiled_accepts_absolute_system_directories(ss, monkeypatch, binpath):
    commands = fake_commands(monkeypatch, ss)

    post(ss, PROFILED, {"nodes": ["node1"], "binpath": binpath, "dry_run": False})

    assert len(commands) == 1


# ── names that ssh would read as options ────────────────────────────────────


@pytest.mark.parametrize("params", [{"node": "-Jevil"}, {"node": "node1", "user": "-Jevil"}])
def test_ssh_targets_cannot_start_with_a_dash(ss, monkeypatch, params):
    ran = []
    monkeypatch.setattr(ss, "_run_cmd", lambda *a, **k: ran.append(a) or ("", 0))

    body = ss.app.test_client().get(
        "/api/stream/test-connection", headers={"X-Scale-Token": ss._AUTH_TOKEN}, query_string=params,
    ).get_data(as_text=True)

    assert "Invalid" in body
    assert ran == []


def test_profiled_refuses_a_node_that_starts_with_a_dash(ss, monkeypatch):
    commands = fake_commands(monkeypatch, ss)

    body = post(ss, PROFILED, {"nodes": ["-oBatchMode"], "dry_run": False})

    assert "Invalid node hostname" in body
    assert commands == []


# ── other web apps on the same machine must not read the token ──────────────


@pytest.mark.parametrize("origin", ["http://localhost:3000", "http://127.0.0.1:8080", "http://localhost"])
def test_other_loopback_ports_cannot_read_the_page(ss, origin):
    response = ss.app.test_client().get("/", headers={"Host": "127.0.0.1:5001", "Origin": origin})

    assert "Access-Control-Allow-Origin" not in response.headers


def test_another_loopback_name_on_the_same_port_still_works(ss):
    headers = {"Host": "127.0.0.1:5001", "Origin": "http://localhost:5001"}

    response = ss.app.test_client().get("/", headers=headers)

    assert response.headers["Access-Control-Allow-Origin"] == "http://localhost:5001"
