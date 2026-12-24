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
