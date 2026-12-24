"""POST /api/stream/nodes: the result has to match what the toolkit did."""
import json

import pytest


class Toolkit:
    """Stands in for the toolkit CLI: a cluster definition that `node add` can fail to update."""

    def __init__(self, defined=(), failing=()):
        self.defined, self.failing = list(defined), set(failing)

    def run(self, cmd, dry_run=False, op=None, **_):
        action, host = cmd[4], cmd[5]
        yield from ()
        if dry_run:
            return 0
        if action == "delete":
            if host not in self.defined:
                return 1
            self.defined.remove(host)
        elif host in self.failing:
            return 1
        else:
            self.defined.append(host)
        return 0


@pytest.fixture
def apply_nodes(ss, monkeypatch):
    monkeypatch.setattr(ss, "_current_operation", None)
    monkeypatch.setattr(ss, "_sudo_isfile", lambda path: True)

    def call(toolkit, *hostnames, dry_run=False):
        monkeypatch.setattr(ss, "stream_process", toolkit.run)
        response = ss.app.test_client().post(
            "/api/stream/nodes", headers={"X-Scale-Token": ss._AUTH_TOKEN},
            json={"toolkit": "/usr/lpp/mmfs/6.0.0.0/ansible-toolkit/spectrumscale", "dry_run": dry_run,
                  "nodes": [{"hostname": name, "roles": ["nsd"]} for name in hostnames]})
        events = [json.loads(line[6:]) for line in response.get_data(as_text=True).splitlines()
                  if line.startswith("data: ")]
        assert events.pop()["type"] == "done"
        return events[-1], ss._current_operation

    return call


def test_a_failed_add_makes_the_operation_an_error_and_names_the_lost_node(apply_nodes):
    toolkit = Toolkit(defined=["n1", "n2"], failing=["n2"])

    last, op = apply_nodes(toolkit, "n1", "n2")

    assert toolkit.defined == ["n1"]
    assert last["type"] == "error"
    assert "n2 (exit code 1, and no longer in the cluster definition)" in last["line"]
    assert op["status"] == "error"
    assert op["lines"][-1] == last["line"]    # what check_operation shows an MCP client


def test_a_new_node_that_fails_is_not_called_lost_and_later_nodes_still_run(apply_nodes):
    toolkit = Toolkit(failing=["n1"])

    last, op = apply_nodes(toolkit, "n1", "n2")

    assert toolkit.defined == ["n2"]
    assert last["line"].endswith("failures: n1 (exit code 1).")
    assert op["status"] == "error"


def test_a_node_without_a_hostname_is_a_failure(apply_nodes):
    last, op = apply_nodes(Toolkit(), "")

    assert last["type"] == "error"
    assert op["status"] == "error"


def test_all_nodes_added_is_a_success(apply_nodes):
    last, op = apply_nodes(Toolkit(defined=["n1"]), "n1", "n2")

    assert last == {"type": "success", "line": "[OK] All node add commands completed."}
    assert op["status"] == "success"


def test_a_dry_run_claims_nothing(apply_nodes):
    last, op = apply_nodes(Toolkit(), "n1", dry_run=True)

    assert "DRY RUN" in last["line"]
    assert op is None
