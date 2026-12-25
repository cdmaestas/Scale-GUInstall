#!/usr/bin/env python3
"""
IBM Storage Scale Toolkit — local backend server
Provides real command execution for the ibm-scale-toolkit.html frontend.

Usage:
    pip install flask
    python3 scale-server.py

Listens on http://127.0.0.1:5001 (loopback only — not accessible from the network)
"""

import contextlib
import glob
import json
import os
import re
import secrets
import select
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit

# Installed packages carry their dependencies in ./vendor (see
# packaging/build-vendor.sh). Added here rather than through PYTHONPATH, which
# child processes such as ansible would inherit and import from.
_VENDOR_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor")
if os.path.isdir(_VENDOR_DIR):
    sys.path.insert(0, _VENDOR_DIR)
    # Leave no __pycache__ behind in a directory the package manager owns.
    sys.dont_write_bytecode = True

from flask import Flask, Response, jsonify, request, stream_with_context

try:
    import waitress as _waitress  # noqa: F401
    _RUNNING_UNDER_WAITRESS = True
except ImportError:
    _RUNNING_UNDER_WAITRESS = False

app = Flask(__name__)

# Generated fresh every time the process starts, kept in memory only, and
# injected into the served HTML (see _serve_sibling_html) so the page can
# authenticate its own requests back to this same process. A restart
# invalidates every previously-loaded tab — they get a 401 with a "reload
# the page" hint until refreshed, which is the intended failure mode.
_AUTH_TOKEN = secrets.token_urlsafe(32)
_TOKEN_HEADER = "X-Scale-Token"
_PUBLIC_PATHS = {"/", "/Scale-GUInstall.html", "/help.html"}


# Hostnames this backend answers to, for both the Host header and CORS origins.
# Exact matches on the parsed hostname only — a prefix match let an attacker's
# page at http://localhost.evil.com read the (public) HTML, and the auth token
# embedded in it, and a missing Host check left DNS rebinding open.
# SCALE_GUINSTALL_ALLOWED_HOSTS (comma-separated) adds names for unusual
# port-forward setups; the default is loopback only.
_LOCAL_HOSTNAMES = frozenset(
    {"localhost", "127.0.0.1", "::1"}
    | {h.strip().lower() for h in os.environ.get("SCALE_GUINSTALL_ALLOWED_HOSTS", "").split(",") if h.strip()}
)


def _hostname_of(netloc):
    """Lower-cased hostname from a Host header value or URL netloc ("localhost:5001",
    "[::1]:5001"), or None if it does not parse."""
    try:
        return urlsplit("//" + netloc).hostname
    except ValueError:
        return None


def _is_local_origin(origin, host):
    """True only for an http origin with an allowed local hostname and the same
    port as `host`, this request's Host header. The port matters: the public page
    carries the auth token, so any other web app on this machine that could read
    it could drive the cluster."""
    try:
        parts = urlsplit(origin)
        return (parts.scheme == "http" and parts.hostname in _LOCAL_HOSTNAMES
                and parts.port == urlsplit("//" + host).port)
    except ValueError:
        return False


def cors(response):
    origin = request.headers.get("Origin", "")
    # Loopback origins only — file:// (null origin) is no longer served as a
    # supported delivery mode (see getBackendUrl() on the frontend); the token
    # below is the real gate, this just narrows who can even see a response.
    if _is_local_origin(origin, request.host):
        response.headers["Access-Control-Allow-Origin"] = origin
    response.headers["Access-Control-Allow-Headers"] = f"Content-Type, {_TOKEN_HEADER}"
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    response.headers["Cache-Control"] = "no-cache"
    response.headers["X-Accel-Buffering"] = "no"
    return response


app.after_request(cors)


@app.before_request
def _require_local_host():
    # Applies to every request, public pages and CORS preflights included: a
    # DNS-rebinding page reaches this server under its own hostname, so a foreign
    # Host header is the signal.
    if _hostname_of(request.host) not in _LOCAL_HOSTNAMES:
        return jsonify({"error": "Unrecognized Host header. This backend only answers on loopback "
                                  "(localhost, 127.0.0.1, ::1); set SCALE_GUINSTALL_ALLOWED_HOSTS to "
                                  "allow another name."}), 421
    return None


@app.before_request
def _require_token():
    # OPTIONS is the CORS preflight itself — browsers never attach custom
    # headers to it, so it can't carry the token and must always be let
    # through untouched.
    if request.method == "OPTIONS" or request.path in _PUBLIC_PATHS:
        return None
    supplied = request.headers.get(_TOKEN_HEADER, "")
    if not secrets.compare_digest(supplied, _AUTH_TOKEN):
        return jsonify({"error": "Unauthorized — missing or invalid auth token. "
                                  "Reload the page served by this backend."}), 401
    return None


# Allow-list of path roots the file browser/validators accept — not a temp-file location.
_ALLOWED_ROOTS = ("/tmp", "/opt", "/usr", "/home", "/root", "/var", "/srv", "/mnt", "/data", "/ibm")  # nosec B108

MMFS_BIN = "/usr/lpp/mmfs/bin"

def mmcmd(*args):
    """Return a subprocess arg list for an mm* command using the full MMFS_BIN path."""
    return [os.path.join(MMFS_BIN, args[0])] + list(args[1:])

_VALID_HOSTNAME_RE = re.compile(r'^(?!-)[a-zA-Z0-9._-]{1,255}$')    # ssh reads "-x" as an option
_VALID_SSH_USER_RE = re.compile(r'^(?!-)[a-zA-Z0-9._-]{1,64}$')

_ALLOWED_GPFS_FLAGS = frozenset({
    "-c", "-p", "-r", "-rc", "-e", "--gplbin_dir", "--list",
    "--ccr-enable", "--ccr-disable", "--ephemeral_port_range",
})

_VALID_MMCHCONFIG_VALUE_RE = re.compile(r'^[A-Za-z0-9.]+$')

# GPFS filesystem / fileset names: alphanumeric plus . _ -
_VALID_GPFS_NAME_RE = re.compile(r'^(?!-)[A-Za-z0-9._-]{1,255}$')

# openssl subject field: printable ASCII, no slash (field delimiter) or null
_VALID_SUBJ_FIELD_RE = re.compile(r'^[A-Za-z0-9 ._@-]{1,128}$')

# GUI username
_VALID_GUI_USERNAME_RE = re.compile(r'^[A-Za-z0-9._-]{1,64}$')

_ALLOWED_GUI_ROLES = frozenset({"SecurityAdmin", "SystemAdmin", "CopyAdmin", "DataAccess", "Monitor"})

_ALLOWED_AFM_MODES = frozenset({"ro", "rw", "sw", "iw", "lg"})

# Shared SSH options for all remote commands: bound the TCP connect phase,
# refuse interactive auth prompts (stdin is already /dev/null, but BatchMode
# also stops ssh itself from trying and waiting), and detect a connection
# that went silent after being established (e.g. slow/broken reverse-DNS
# lookup on the remote sshd, a dropped connection with no FIN/RST) rather
# than hanging indefinitely.
_SSH_OPTS = [
    "-o", "ConnectTimeout=10",
    "-o", "BatchMode=yes",
    "-o", "ServerAliveInterval=5",
    "-o", "ServerAliveCountMax=2",
]

# Block device path passed to wipefs on a remote node — must start with
# /dev/ (rules out flag injection via a leading '-') and stay within a
# conservative character set. wipefs itself validates that the target is
# an actual block device.
_VALID_DEVICE_PATH_RE = re.compile(r'^/dev/[A-Za-z0-9/_-]{1,128}$')


def resolve_path(path):
    """
    Resolve a path and verify it starts with a known safe root.
    Returns (resolved_path, None) on success, (None, error_message) on failure.
    """
    if not path:
        return None, "No path provided."
    resolved = os.path.abspath(path)
    if not any(resolved.startswith(root) for root in _ALLOWED_ROOTS):
        return None, f"Path not within an allowed directory: {resolved}"
    return resolved, None


# ---------------------------------------------------------------------------
# Serve the frontend HTML
# ---------------------------------------------------------------------------

def _serve_sibling_html(filename):
    """Serve a static HTML file from the same directory as this script."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), filename)
    if not os.path.isfile(path):
        return f"{filename} not found next to scale-server.py", 404
    with open(path, encoding="utf-8") as f:
        content = f.read()
    if filename == "Scale-GUInstall.html":
        # Only the main app makes authenticated backend calls — help.html is
        # static reference content and never needs the token. Inserted as
        # the first thing in <head> so it's present before any <script>
        # (even one that happened to live in <head>) could read it.
        content = content.replace(
            "<head>",
            f'<head>\n<meta name="scale-guinstall-token" content="{_AUTH_TOKEN}">',
            1,
        )
    return content, 200, {"Content-Type": "text/html; charset=utf-8"}


@app.route("/")
@app.route("/Scale-GUInstall.html")
def index():
    return _serve_sibling_html("Scale-GUInstall.html")


@app.route("/help.html")
def help_page():
    return _serve_sibling_html("help.html")


# ---------------------------------------------------------------------------
# Persisted GUI configuration (nodes/NSDs/filesystem/protocols/etc. — the
# same shape as the frontend's `state` object and its existing manual
# Export/Import Config feature). Autosaved by the frontend so work survives
# a reload; optimistic locking via a revision counter stops one tab from
# silently clobbering another's more recent save.
# ---------------------------------------------------------------------------

_CONFIG_DIR = "/var/lib/scale-guinstall"
_CONFIG_PATH = os.path.join(_CONFIG_DIR, "config.json")
_config_lock = threading.Lock()


def _config_read_locked():
    """
    Must be called while holding _config_lock. Returns (revision, data,
    corrupted). A missing file is the normal "nothing saved yet" case —
    corrupted is only set when the file exists but isn't readable as the
    expected JSON shape, so callers can tell "nothing there" apart from
    "something was there and couldn't be read" instead of both silently
    behaving like an empty config.
    """
    try:
        with open(_CONFIG_PATH, encoding="utf-8") as f:
            obj = json.load(f)
        return int(obj.get("revision", 0)), obj.get("data"), False
    except FileNotFoundError:
        return 0, None, False
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        app.logger.error("config.json exists but could not be read as valid config "
                          "(revision reset to 0): %s", exc)
        return 0, None, True


@app.route("/api/config", methods=["GET", "POST", "OPTIONS"])
def config_endpoint():
    if request.method == "OPTIONS":
        return "", 204

    if request.method == "GET":
        with _config_lock:
            revision, data, corrupted = _config_read_locked()
        resp = {"revision": revision, "data": data}
        if corrupted:
            resp["warning"] = "Saved configuration file was unreadable and could not be restored."
        return jsonify(resp)

    # POST
    body = request.get_json(silent=True) or {}
    data = body.get("data")
    client_revision = body.get("revision")
    if data is None or not isinstance(client_revision, int):
        return jsonify({"error": "Request must include 'data' and an integer 'revision'."}), 400

    with _config_lock:
        current_revision, _, _corrupted = _config_read_locked()
        if client_revision != current_revision:
            return jsonify({
                "error": "Config changed elsewhere since you loaded it.",
                "revision": current_revision,
            }), 409

        new_revision = current_revision + 1
        try:
            os.makedirs(_CONFIG_DIR, exist_ok=True)
            os.chmod(_CONFIG_DIR, 0o700)  # cluster topology, not for other local users
            fd, tmp_path = tempfile.mkstemp(dir=_CONFIG_DIR, prefix=".config.", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump({"revision": new_revision, "data": data}, f)
                os.replace(tmp_path, _CONFIG_PATH)
            except OSError:
                with contextlib.suppress(OSError):
                    os.unlink(tmp_path)
                raise
        except OSError as exc:
            return jsonify({
                "error": f"Could not write config: {exc}. Config persistence needs write access "
                         f"to {_CONFIG_DIR} — the packaged service runs as root; from source, run "
                         "as a user with access to that directory."
            }), 500

    return jsonify({"revision": new_revision})


# ---------------------------------------------------------------------------
# Probe installed Scale version under /usr/lpp/mmfs
# ---------------------------------------------------------------------------

_SUDO_CHECK_TIMEOUT = 10  # seconds; a stale NFS mount must not wedge a request thread

def _sudo_test(flag, path):
    """Run `sudo -n test <flag> <path>`; False on failure, non-zero exit, or timeout."""
    try:
        return subprocess.run(["sudo", "-n", "test", flag, path],
                              capture_output=True, timeout=_SUDO_CHECK_TIMEOUT).returncode == 0
    except subprocess.TimeoutExpired:
        return False

def _sudo_isfile(path):
    """Return True if path is an existing regular file, using sudo to bypass permission checks."""
    return _sudo_test("-f", path)

def _sudo_isdir(path):
    """Return True if path is an existing directory, using sudo to bypass permission checks."""
    return _sudo_test("-d", path)

def _sudo_listdir(path):
    """Return the entries in path using sudo. Raises OSError if the listing
    times out or `ls` fails — an empty directory and a failed listing must not
    look the same (callers used to report "no versions found" / "no .md5 files"
    for a timeout)."""
    try:
        r = subprocess.run(["sudo", "-n", "ls", path],
                           capture_output=True, text=True, timeout=_SUDO_CHECK_TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        raise OSError(f"listing {path} timed out after {_SUDO_CHECK_TIMEOUT}s") from exc
    if r.returncode != 0:
        detail = (r.stderr or "").strip() or f"ls exited {r.returncode}"
        raise OSError(f"cannot list {path}: {detail}")
    return r.stdout.split()

def _diagnose_path(path):
    """
    Explain WHY a path check failed instead of a bare False.
    Distinguishes: file exists / missing / parent unreadable / sudo unavailable.
    Returns a human-readable reason string.
    """
    # Is sudo itself usable non-interactively?
    try:
        sudo_ok = subprocess.run(["sudo", "-n", "true"],
                                 capture_output=True, timeout=_SUDO_CHECK_TIMEOUT)
    except subprocess.TimeoutExpired:
        return "sudo -n timed out — the backend cannot inspect root-owned paths."
    if sudo_ok.returncode != 0:
        detail = sudo_ok.stderr.decode(errors="replace").strip()
        return (f"sudo is not available without a password ({detail or 'sudo -n failed'}). "
                "The backend needs passwordless sudo to inspect root-owned paths.")
    if _sudo_test("-e", path):
        return f"{path} exists but is not a regular file."
    # Walk up to find the first existing ancestor. Only include its listing
    # for paths under /usr/lpp/mmfs — never expose arbitrary root-only dirs.
    parent = os.path.dirname(path)
    while parent and parent != "/":
        if _sudo_isdir(parent):
            if path.startswith("/usr/lpp/mmfs/"):
                try:
                    entries = _sudo_listdir(parent)
                except OSError as exc:
                    return f"{path} does not exist ({exc})."
                listing = ", ".join(entries[:12]) + ("…" if len(entries) > 12 else "")
                return f"{path} does not exist. Contents of {parent}: [{listing}]"
            return f"{path} does not exist (nearest existing directory: {parent})."
        parent = os.path.dirname(parent)
    return f"{path} does not exist (no readable ancestor directory found)."


@app.route("/api/probe/mmfs")
def probe_mmfs():
    """
    Check /usr/lpp/mmfs for installed IBM Storage Scale versions.
    Returns the latest version found and the path to the spectrumscale binary.
    Uses sudo for all filesystem checks — /usr/lpp/mmfs is typically root-owned.
    """
    base = "/usr/lpp/mmfs"
    ver_re = re.compile(r"^(\d+)\.(\d+)\.(\d+)\.(\d+)$")

    if not _sudo_isdir(base):
        return jsonify({"found": False, "reason": _diagnose_path(base)})

    try:
        base_entries = _sudo_listdir(base)
    except OSError as exc:
        return jsonify({"found": False, "reason": str(exc)})

    versions = []
    for entry in base_entries:
        m = ver_re.match(entry)
        if m:
            versions.append((tuple(int(x) for x in m.groups()), entry))

    if not versions:
        return jsonify({"found": False, "reason": f"No version directories found in {base}"})

    versions.sort(key=lambda x: x[0], reverse=True)
    _, latest_str = versions[0]

    # Locations to search for the spectrumscale binary, in preference order
    _TOOLKIT_SUBDIRS = ["ansible-toolkit", "installer", ""]

    def find_toolkit(ver_str):
        for sub in _TOOLKIT_SUBDIRS:
            tp = (os.path.join(base, ver_str, sub, "spectrumscale") if sub
                  else os.path.join(base, ver_str, "spectrumscale"))
            if _sudo_isfile(tp):
                return tp
        return None

    toolkit_path = find_toolkit(latest_str)

    # Build per-version toolkit map for all detected versions
    version_map = {}
    for _, vstr in versions:
        version_map[vstr] = find_toolkit(vstr)

    all_versions = [v for _, v in sorted(versions, key=lambda x: x[0], reverse=True)]

    return jsonify({
        "found": True,
        "version": latest_str,
        "all_versions": all_versions,
        "version_map": version_map,
        "toolkit_path": toolkit_path,
        "base": base,
    })


# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------

@app.route("/api/ping")
def ping():
    return jsonify({"ok": True})


# ---------------------------------------------------------------------------
# Network interface probe
# ---------------------------------------------------------------------------

@app.route("/api/probe/interfaces")
def probe_interfaces():
    """Return non-loopback IPv4 addresses visible on this installer node."""
    try:
        result = subprocess.run(
            ["ip", "-4", "-o", "addr", "show", "scope", "global"],
            capture_output=True, text=True, timeout=5
        )
        addresses = []
        for line in result.stdout.splitlines():
            ip_m = re.search(r"inet (\d+\.\d+\.\d+\.\d+)", line)
            iface_m = re.search(r"^\d+:\s+(\S+)", line)
            if ip_m:
                addresses.append({
                    "ip": ip_m.group(1),
                    "interface": iface_m.group(1) if iface_m else "?",
                })
        return jsonify({"ok": True, "addresses": addresses})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc), "addresses": []})


# ---------------------------------------------------------------------------
# File existence check
# ---------------------------------------------------------------------------

@app.route("/api/check-file")
def check_file():
    path, err = resolve_path(request.args.get("path", "").strip())
    if err:
        return jsonify({"exists": False, "error": err}), 400
    return jsonify({"exists": _sudo_isfile(path), "path": path})


@app.route("/api/browse/files")
def browse_files():
    """
    List filenames in a directory, optionally filtered by extension. Backs
    the "Find here" pickers in the UI so users can pick a file already on
    the installer node without typing its full path — this app has no way
    to browse the machine the browser itself is running on (typically a
    workstation over an SSH tunnel, not the installer node), so this is a
    directory listing on the server side, not an <input type="file">.
    """
    directory, err = resolve_path(request.args.get("dir", "").strip())
    ext = request.args.get("ext", "").strip().lstrip(".").lower()
    if err:
        return jsonify({"error": err}), 400
    if not _sudo_isdir(directory):
        return jsonify({"error": _diagnose_path(directory)}), 400
    try:
        entries = _sudo_listdir(directory)
    except OSError as exc:
        return jsonify({"error": str(exc)}), 500
    if ext:
        entries = [e for e in entries if e.lower().endswith("." + ext)]
    entries.sort()
    return jsonify({"dir": directory, "files": entries})


# ---------------------------------------------------------------------------
# Running toolkit processes: inspect and kill
# ---------------------------------------------------------------------------

@app.route("/api/spectrumscale/running")
def spectrumscale_running():
    procs = _running_spectrumscale()
    if procs is None:
        return jsonify({"error": "process check failed (pgrep unavailable)"}), 500
    return jsonify({"processes": [{"pid": p, "cmd": c} for p, c in procs]})


@app.route("/api/spectrumscale/kill", methods=["POST", "OPTIONS"])
def spectrumscale_kill():
    """Kill all running spectrumscale CLI invocations (never the backend service)."""
    if request.method == "OPTIONS":
        return "", 204
    body = request.get_json(silent=True) or {}
    dry_run = bool(body.get("dry_run", True))
    source = request.headers.get("X-Scale-Client", "web")

    procs = _running_spectrumscale()
    if procs is None:
        return jsonify({"error": "process check failed (pgrep unavailable) — nothing killed"}), 500
    if not procs:
        return jsonify({"killed": [], "remaining": [], "message": "No spectrumscale processes running."})

    if dry_run:
        return jsonify({
            "dry_run": True,
            "would_kill": [{"pid": p, "cmd": c} for p, c in procs],
            "message": f"[DRY RUN] Would send SIGTERM (then SIGKILL if needed) to {len(procs)} process(es).",
        })

    op, busy = _claim_operation("kill", source)
    if busy:
        return jsonify({
            "error": f"Another operation is already running: {busy['name']} "
                     f"(started via {busy['source']} at {_iso(busy['started_at'])}).",
        }), 409

    try:
        pids = [str(p) for p, _ in procs]
        subprocess.run(["sudo", "-n", "kill", "-TERM"] + pids,
                       capture_output=True, timeout=_SUDO_CHECK_TIMEOUT)
        time.sleep(2)
        remaining = _running_spectrumscale()
        if remaining:
            subprocess.run(["sudo", "-n", "kill", "-KILL"] + [str(p) for p, _ in remaining],
                           capture_output=True, timeout=_SUDO_CHECK_TIMEOUT)
            time.sleep(1)
            remaining = _running_spectrumscale()
        if remaining is None:
            _release_operation(op, "error")
            return jsonify({
                "killed":    [{"pid": p, "cmd": c} for p, c in procs],
                "remaining": [],
                "error":     "post-kill process check failed — verify manually with: pgrep -af spectrumscale",
            }), 500
        _release_operation(op, "success" if not remaining else "error")
        return jsonify({
            "killed":    [{"pid": p, "cmd": c} for p, c in procs],
            "remaining": [{"pid": p, "cmd": c} for p, c in remaining],
        })
    finally:
        if op["status"] == "running":
            _release_operation(op, "error")


# ---------------------------------------------------------------------------
# SSE helpers
# ---------------------------------------------------------------------------

def sse(type_, line):
    """Format a single Server-Sent Event."""
    return f"data: {json.dumps({'type': type_, 'line': line})}\n\n"


def sse_final_status(dry_run, ok_line):
    """
    The final "did it work" event after `rc = yield from stream_process(...,
    dry_run=dry_run)` comes back 0. A dry run's rc is always 0 (see
    stream_process's dry_run branch) — without this, every mutating
    endpoint yielded the exact same "success"-typed, real-completion-
    worded event whether or not anything actually ran, discovered by
    testing start_setup's dry_run against a real cluster and seeing
    "[OK] Installation service setup complete." right after a line that
    said the command was never executed. A consumer that keys off event
    type (the MCP server, a future non-web client) could not tell dry-run
    validation from real success without reading and understanding the
    line text too. Reuses the "dryrun" type stream_process itself already
    emits, so filtering on type alone is now enough either way.
    """
    if dry_run:
        return sse("dryrun", "[DRY RUN] Validated — not executed. Would report: " + ok_line)
    return sse("success", ok_line)


def sse_response(generator):
    """Wrap a generator in a streaming Response with correct SSE headers."""
    headers = {
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
    }
    if not _RUNNING_UNDER_WAITRESS:
        # Force a fresh TCP connection per request instead of reusing a
        # persistent one. On Werkzeug's dev server, reusing a keep-alive
        # connection for a rapid back-to-back sequence of chunked streaming
        # responses — e.g. the bulk-wipe loop, which issues one SSE request
        # per disk in immediate succession — could leave the next request on
        # that connection unserviced, looking exactly like a hang from the
        # browser's side, even though the prior request completed cleanly
        # server-side. Only reproduced against a real multi-node cluster,
        # not in a synthetic local test, so this stays as a precaution on
        # the Werkzeug fallback path. It can't be applied under waitress at
        # all: waitress is a strict WSGI server and PEP 3333 forbids an
        # application from setting hop-by-hop headers like Connection —
        # doing so raises AssertionError on every request. Waitress manages
        # its own connection lifecycle instead, and as a real production
        # WSGI server is far less likely to share this dev-server-specific
        # bug — but that hasn't been (and, without the original hardware,
        # can't be) directly verified here.
        headers["Connection"] = "close"
    return Response(
        stream_with_context(generator),
        mimetype="text/event-stream",
        headers=headers,
    )


# ---------------------------------------------------------------------------
# Current-operation buffer — lets any client (the web UI or the MCP server)
# see what the single most recent/in-flight mutating operation is doing,
# independent of which HTTP connection is attached to it. Scoped to one
# whole logical request (e.g. "add these 5 nodes"), not one stream_process()
# call — several v1 endpoints call stream_process() more than once per
# request (stream_nodes loops per-node; stream_apply_cluster_config loops
# over gpfs flags plus three helper calls), and scoping per-call would let a
# second request race into the gap between those calls.
# ---------------------------------------------------------------------------

_operation_lock = threading.Lock()
_current_operation = None  # None when idle; a dict while running or just-finished


def _claim_operation(name, source):
    """
    Atomically check-and-claim the single operation slot. Returns (op, busy_op)
    where exactly one of the two is None. Call this once, after validation and
    before any dry_run=False mutating work begins; release it with
    _release_operation() in the same endpoint's finally block.
    """
    global _current_operation
    with _operation_lock:
        if _current_operation is not None and _current_operation["status"] == "running":
            return None, dict(_current_operation)
        op = {
            "id": secrets.token_hex(8),
            "name": name,
            "source": source,
            "started_at": time.time(),
            "finished_at": None,
            "status": "running",
            "rc": None,
            "lines": [],
        }
        _current_operation = op
        return op, None


def _release_operation(op, status, rc=None):
    """Mark a claimed operation finished. status is 'success' or 'error'."""
    with _operation_lock:
        op["status"] = status
        op["rc"] = rc
        op["finished_at"] = time.time()


def _append_operation_line(op, line):
    if op is not None:
        with _operation_lock:
            op["lines"].append(line)


def _running_spectrumscale():
    """
    Return [(pid, cmdline), ...] for running spectrumscale CLI invocations,
    or None if the check itself failed (pgrep missing or timed out).
    Excludes this backend, pgrep itself, and anything that is not an actual
    toolkit command (scaleadmd and the scale-guinstall service never match).

    Callers MUST treat None as "cannot verify" and refuse to proceed — a
    concurrency guard that fails open is worse than no guard at all.
    """
    try:
        r = subprocess.run(["pgrep", "-af", "spectrumscale"],
                           capture_output=True, text=True, timeout=_SUDO_CHECK_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as exc:
        app.logger.error("concurrency check failed: pgrep unavailable: %s", exc)
        return None
    procs = []
    for line in r.stdout.splitlines():
        pid, _, cmdline = line.strip().partition(" ")
        if not pid.isdigit():
            continue
        if "scale-server.py" in cmdline or "pgrep" in cmdline:
            continue
        procs.append((int(pid), cmdline))
    return procs


def stream_process(cmd, cwd=None, stdin_text=None, timeout=None, dry_run=False, op=None):
    """
    Run *cmd* as a subprocess and yield SSE lines from stdout/stderr.
    Does NOT yield a done event — the caller is responsible for that.
    Returns the process exit code via StopIteration.value (yield from).

    stdin is /dev/null by default so an interactive prompt in the child
    reads EOF and fails visibly instead of hanging the stream forever.
    Pass stdin_text to answer a known prompt (e.g. "y\\n").

    timeout: optional wall-clock seconds. Without it, a read blocks
    indefinitely until the child's stdout hits EOF — normally when the
    child exits, but an ssh session in particular does not close stdout
    until every process that inherited the fd exits, including anything
    the remote command spawned and left behind. A remote command can
    therefore leave the local ssh client (and this generator) hanging
    forever even though it "finished". Pass timeout for any ssh-based
    command where that risk matters; the process is killed and a timeout
    error reported instead of hanging the caller (and, transitively, any
    UI loop awaiting it) forever. None (default) preserves the original
    unbounded behavior for existing callers.

    If cmd invokes the spectrumscale toolkit and another toolkit command is
    already running, refuses to start and returns 1 — concurrent toolkit
    invocations corrupt the cluster definition.

    dry_run: when True, skip the concurrency guard and Popen entirely —
    yield a single "dryrun"-type line describing what would run and return
    0. Callers must not claim the operation buffer (see op below) for a
    dry-run call; it's read-only in every observable way.

    op: an operation-buffer handle from _claim_operation(), or None. Every
    output line is also appended to it (via _append_operation_line) so a
    second client — a refreshed browser tab, an MCP check_operation call —
    can see this command's output even though it didn't make this specific
    HTTP request. The caller owns claiming/releasing op; this function only
    appends to whatever it's handed.
    """
    if dry_run:
        yield sse("dryrun", "[DRY RUN] Inputs validated; command not executed: " + " ".join(cmd))
        return 0

    if any(str(a).endswith("spectrumscale") for a in cmd):
        busy = _running_spectrumscale()
        if busy is None:
            line = ("[ERROR] Cannot verify that no other spectrumscale command is "
                     "running (pgrep failed) — refusing to start. Check that procps "
                     "is installed and the backend host is healthy.")
            yield sse("error", line)
            _append_operation_line(op, line)
            return 1
        if busy:
            line = "[ERROR] Another spectrumscale command is already running:"
            yield sse("error", line)
            _append_operation_line(op, line)
            for pid, cmdline in busy:
                line = f"[ERROR]   PID {pid}: {cmdline}"
                yield sse("error", line)
                _append_operation_line(op, line)
            line = "[ERROR] Wait for it to finish, or kill it from Settings → Running Toolkit Processes."
            yield sse("error", line)
            _append_operation_line(op, line)
            return 1
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        cwd=cwd,
        bufsize=0,  # unbuffered — don't wait for a full buffer before yielding
    )
    try:
        if stdin_text is not None:
            try:
                proc.stdin.write(stdin_text.encode())
                proc.stdin.close()
            except BrokenPipeError:
                pass  # child exited before reading — its output/rc tell the story

        if timeout is None:
            for raw_line in iter(proc.stdout.readline, b""):
                line = raw_line.decode("utf-8", errors="replace").rstrip()
                if line:
                    yield sse("normal", line)
                    _append_operation_line(op, line)
        else:
            deadline = time.monotonic() + timeout
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    # Distinguish the two ways this can happen: the command
                    # itself is still running (proc.poll() is None), vs. it
                    # already exited but something it spawned inherited the
                    # fd and is still holding the pipe open behind it.
                    already_exited = proc.poll() is not None
                    proc.kill()
                    proc.wait()
                    if already_exited:
                        line = (f"[ERROR] Command exited, but the connection did not close within "
                                 f"{timeout}s — something it left running on the remote side is "
                                 "still holding it open (not a network drop). Killed the local side.")
                    else:
                        line = (f"[ERROR] Command produced no output and did not exit within "
                                 f"{timeout}s — killed it.")
                    yield sse("error", line)
                    _append_operation_line(op, line)
                    return 124  # conventional shell timeout exit code
                ready, _, _ = select.select([proc.stdout], [], [], remaining)
                if not ready:
                    continue  # nothing to read yet — loop back and re-check the deadline
                raw_line = proc.stdout.readline()
                if raw_line == b"":
                    break  # real EOF
                line = raw_line.decode("utf-8", errors="replace").rstrip()
                if line:
                    yield sse("normal", line)
                    _append_operation_line(op, line)

        proc.wait()
        return proc.returncode  # available to caller via: rc = yield from stream_process(...)
    finally:
        # Best-effort: if this generator is abandoned mid-stream (the caller
        # stops iterating — e.g. an MCP client that reads one event and
        # drops the connection) Python throws GeneratorExit at the
        # suspended yield above with no other cleanup path. proc.kill() on
        # an already-exited process is a documented no-op (subprocess
        # checks returncode is None first), so this is always safe to call.
        # wait() after it reaps the child immediately — without it, a
        # killed-but-unreaped process sits as a zombie until something else
        # happens to poll()/wait() on it (e.g. Popen.__del__ at GC time).
        proc.kill()
        proc.wait()


def _iso(ts):
    return None if ts is None else datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


@app.route("/api/operation/current")
def operation_current():
    """
    Read-only status of the single current-operation slot (see
    _claim_operation). Lets a second client — a refreshed browser tab, an
    MCP check_operation call — see what the most recent mutating operation
    is doing, or did, regardless of which HTTP connection started it.
    """
    with _operation_lock:
        op = dict(_current_operation) if _current_operation is not None else None
    if op is None:
        return jsonify({"status": "idle"})
    return jsonify({
        "id": op["id"],
        "name": op["name"],
        "source": op["source"],
        "started_at": _iso(op["started_at"]),
        "finished_at": _iso(op["finished_at"]),
        "status": op["status"],
        "rc": op["rc"],
        "lines": op["lines"],
    })


# ---------------------------------------------------------------------------
# Extract (unzip)
# ---------------------------------------------------------------------------

@app.route("/api/stream/extract")
def stream_extract():
    zip_path, _zip_err = resolve_path(request.args.get("zip", "").strip())
    dest,     _dst_err = resolve_path(request.args.get("dest", "").strip())

    def generate():
        try:
            if _zip_err:
                yield sse("error", f"[ERROR] Invalid zip path: {_zip_err}")
                return
            if _dst_err:
                yield sse("error", f"[ERROR] Invalid destination path: {_dst_err}")
                return

            if not _sudo_isfile(zip_path):
                yield sse("error", f"[ERROR] File not usable: {zip_path}")
                yield sse("error", f"[ERROR] {_diagnose_path(zip_path)}")
                return

            if not dest:
                yield sse("error", "[ERROR] No extraction destination provided.")
                return

            rc = subprocess.run(["sudo", "-n", "mkdir", "-p", dest],
                                capture_output=True, timeout=_SUDO_CHECK_TIMEOUT).returncode
            if rc != 0:
                yield sse("error", f"[ERROR] Cannot create destination directory: {dest}")
                return

            yield sse("info", f"$ sudo unzip -o {zip_path} -d {dest}")
            rc = yield from stream_process(["sudo", "-n", "unzip", "-o", zip_path, "-d", dest])

            if rc == 0:
                yield sse("success", "[OK] Extraction complete.")
            else:
                yield sse("error", f"[ERROR] unzip exited with code {rc}.")

            # Find the self-extracting *-install script at the top level of dest
            installer_path = None
            try:
                dest_entries = _sudo_listdir(dest)
            except OSError as exc:
                yield sse("error", f"[ERROR] {exc}")
                return
            for entry in dest_entries:
                if entry.endswith("-install") and _sudo_isfile(os.path.join(dest, entry)):
                    installer_path = os.path.join(dest, entry)
                    break

            if installer_path:
                yield sse("success", f"[OK] Installer script found: {installer_path}")
                yield sse("hint", installer_path)
            else:
                yield sse("warn", f"[WARN] No *-install script found in {dest}.")
                yield sse("warn", "[WARN] Check the extracted directory structure manually.")

        except Exception as exc:
            yield sse("error", f"[ERROR] Unexpected server error: {exc}")
        finally:
            # Always send done so the client knows the stream has ended
            yield sse("done", "")

    return sse_response(generate())


# ---------------------------------------------------------------------------
# Verify checksum
# ---------------------------------------------------------------------------

@app.route("/api/stream/checksum")
def stream_checksum():
    directory, _dir_err = resolve_path(request.args.get("dir", "").strip())

    def generate():
        try:
            if _dir_err:
                yield sse("error", f"[ERROR] Invalid directory: {_dir_err}")
                return

            if not _sudo_isdir(directory):
                yield sse("error", f"[ERROR] Directory not usable: {directory}")
                yield sse("error", f"[ERROR] {_diagnose_path(directory)}")
                return

            try:
                directory_entries = _sudo_listdir(directory)
            except OSError as exc:
                yield sse("error", f"[ERROR] {exc}")
                return
            md5_files = [f for f in directory_entries if f.endswith(".md5")]
            if not md5_files:
                yield sse("error", f"[ERROR] No .md5 files found in {directory}")
                yield sse("error", "[ERROR] Make sure Step 1 (extract) completed successfully.")
                return

            yield sse("info", f"$ cd {directory} && sudo md5sum -c *.md5")
            # chdir must happen under sudo — the dir itself may be root-only
            inner = f"cd {shlex.quote(directory)} && md5sum -c " + " ".join(shlex.quote(f) for f in md5_files)
            rc = yield from stream_process(["sudo", "-n", "sh", "-c", inner])

            if rc == 0:
                yield sse("success", "[OK] All checksums verified.")
            else:
                yield sse("error", f"[ERROR] Checksum verification failed (exit code {rc}).")
                yield sse("error", "[ERROR] The package may be corrupt. Re-download and try again.")

        except Exception as exc:
            yield sse("error", f"[ERROR] Unexpected server error: {exc}")
        finally:
            yield sse("done", "")

    return sse_response(generate())


# ---------------------------------------------------------------------------
# Run installer
# ---------------------------------------------------------------------------

@app.route("/api/stream/install")
def stream_install():
    installer,  _inst_err = resolve_path(request.args.get("installer", "").strip())
    target_dir, _dir_err  = resolve_path(request.args.get("dir", "").strip())

    def generate():
        try:
            if _inst_err:
                yield sse("error", f"[ERROR] Invalid installer path: {_inst_err}")
                return
            if _dir_err:
                yield sse("error", f"[ERROR] Invalid target directory: {_dir_err}")
                return

            if not _sudo_isfile(installer):
                yield sse("error", f"[ERROR] Installer not usable: {installer}")
                yield sse("error", f"[ERROR] {_diagnose_path(installer)}")
                yield sse("error", "[ERROR] Run Step 1 first, or check the installer path.")
                return

            if not target_dir:
                yield sse("error", "[ERROR] No --dir target directory provided.")
                return

            cmd = ["sudo", "-n", "sh", installer, "--dir", target_dir, "--silent"]
            yield sse("info", f"$ {' '.join(cmd)}")
            rc = yield from stream_process(cmd)

            if rc == 0:
                yield sse("success", "[OK] Installer completed successfully.")
                yield sse("success", f"[OK] Scale files installed to: {target_dir}")
            else:
                yield sse("error", f"[ERROR] Installer exited with code {rc}.")

        except Exception as exc:
            yield sse("error", f"[ERROR] Unexpected server error: {exc}")
        finally:
            yield sse("done", "")

    return sse_response(generate())


# ---------------------------------------------------------------------------
# Check Python version
# ---------------------------------------------------------------------------

def _parse_python_version(binary):
    """Run *binary* --version and return (major, minor, version_str, binary) or None."""
    try:
        result = subprocess.run(
            [binary, "--version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=5,
        )
        parts = result.stdout.strip().split()
        if len(parts) == 2 and parts[0] == "Python":
            major, minor, *_ = parts[1].split(".")
            return int(major), int(minor), parts[1], binary
    except (OSError, subprocess.TimeoutExpired, ValueError):
        # Binary missing, hung, or emitted an unparseable version — not a
        # usable interpreter; the caller falls through to other candidates.
        pass
    return None


def find_compliant_python():
    """
    Search for the highest Python >= 3.10 available on this system.

    Strategy (in order):
    1. Probe versioned binaries python3.13 … python3.10 in common bin dirs.
    2. Query the package manager (dnf/rpm or apt/dpkg) for installed packages.
    3. Fall back to the default `python3` symlink.

    Returns (major, minor, version_str, binary_path) or None.
    """
    search_dirs = ["/usr/bin", "/usr/local/bin", "/opt/rh/rh-python*/root/usr/bin",
                   "/opt/rh/python*/root/usr/bin"]
    candidates = []

    # 1. Probe versioned binaries from newest to oldest
    for minor in range(13, 9, -1):  # 13 down to 10
        for d in search_dirs:
            for path in glob.glob(os.path.join(d, f"python3.{minor}")):
                info = _parse_python_version(path)
                if info and (info[0], info[1]) >= (3, 10):
                    candidates.append(info)

    if candidates:
        # Return the highest version found
        return max(candidates, key=lambda x: (x[0], x[1]))

    # 2. Ask package manager for installed python3.x packages
    pkg_binaries = []
    # dnf/rpm (RHEL, CentOS, Fedora)
    try:
        r = subprocess.run(
            ["rpm", "-qa", "--queryformat", "%{NAME}\n"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=10,
        )
        for pkg in r.stdout.splitlines():
            if pkg.startswith("python3") and pkg[7:].isdigit():
                minor_str = pkg[7:]
                binary = f"/usr/bin/python3.{minor_str}"
                if os.path.isfile(binary):
                    pkg_binaries.append(binary)
    except (OSError, subprocess.TimeoutExpired):
        pass  # rpm not present on this distro — try dpkg next
    # apt/dpkg (Debian, Ubuntu)
    try:
        r = subprocess.run(
            ["dpkg", "-l", "python3.*"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=10,
        )
        for line in r.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0] == "ii" and parts[1].startswith("python3."):
                suffix = parts[1].split("python3.")[1].split(":")[0]
                if suffix.isdigit():
                    binary = f"/usr/bin/python3.{suffix}"
                    if os.path.isfile(binary):
                        pkg_binaries.append(binary)
    except (OSError, subprocess.TimeoutExpired):
        pass  # dpkg not present on this distro — fall back to python3

    for binary in pkg_binaries:
        info = _parse_python_version(binary)
        if info and (info[0], info[1]) >= (3, 10):
            candidates.append(info)

    if candidates:
        return max(candidates, key=lambda x: (x[0], x[1]))

    # 3. Fall back to default python3 symlink
    info = _parse_python_version("python3")
    if info and (info[0], info[1]) >= (3, 10):
        return info

    return None


@app.route("/api/stream/checkpython")
def stream_checkpython():
    def generate():
        try:
            yield sse("info", "$ Searching for Python >= 3.10 on this system...")
            info = find_compliant_python()

            if info is None:
                yield sse("error", "[ERROR] No Python >= 3.10 installation found.")
                yield sse("error", "[ERROR] Install Python 3.10+ via your package manager and try again.")
                return

            _, _, version_str, binary = info
            yield sse("normal", f"Found: {binary} — Python {version_str}")
            yield sse("success", f"[OK] Python {version_str} — meets the requirement (>= 3.10).")

        except Exception as exc:
            yield sse("error", f"[ERROR] Unexpected server error: {exc}")
        finally:
            yield sse("done", "")

    return sse_response(generate())


@app.route("/api/stream/setup")
def stream_setup():
    directory, _dir_err = resolve_path(request.args.get("dir", "").strip())
    server_ip  = request.args.get("ip", "").strip()
    bin_override = request.args.get("bin", "").strip()
    dry_run    = request.args.get("dry_run", "false").lower() in ("true", "1", "yes")
    source     = request.headers.get("X-Scale-Client", "web")

    def generate():
        op = None
        try:
            if not server_ip:
                yield sse("error", "[ERROR] No server IP address provided.")
                return
            if not _VALID_HOSTNAME_RE.fullmatch(server_ip):
                yield sse("error", f"[ERROR] Invalid IP/hostname: {server_ip!r}")
                return

            if bin_override:
                # Caller supplied the full path — validate and use it directly
                bin_path, bin_err = resolve_path(bin_override)
                if bin_err:
                    yield sse("error", f"[ERROR] Invalid toolkit path: {bin_err}")
                    return
                if not _sudo_isfile(bin_path):
                    yield sse("error", f"[ERROR] spectrumscale not usable at: {bin_path}")
                    yield sse("error", f"[ERROR] {_diagnose_path(bin_path)}")
                    return
                spectrumscale_bin = bin_path
            else:
                if _dir_err:
                    yield sse("error", f"[ERROR] Invalid working directory: {_dir_err}")
                    return
                # Check ansible-toolkit/ then installer/ then root of working dir
                for sub in ("ansible-toolkit", "installer", ""):
                    candidate = (os.path.join(directory, sub, "spectrumscale") if sub
                                 else os.path.join(directory, "spectrumscale"))
                    if _sudo_isfile(candidate):
                        spectrumscale_bin = candidate
                        break
                else:
                    spectrumscale_bin = os.path.join(directory, "ansible-toolkit", "spectrumscale")

            if not _sudo_isfile(spectrumscale_bin):
                yield sse("error", f"[ERROR] spectrumscale not usable at: {spectrumscale_bin}")
                yield sse("error", f"[ERROR] {_diagnose_path(spectrumscale_bin)}")
                yield sse("error", "[ERROR] If the toolkit is not extracted, run Step 3 (installer) first.")
                return

            # Verify system python3 >= 3.10
            py_info = find_compliant_python()
            if py_info is None:
                yield sse("error", "[ERROR] No Python >= 3.10 installation found.")
                yield sse("error", "[ERROR] Use 'Check Python Version' above to confirm, then upgrade Python.")
                return
            _, _, py_ver_str, py_binary = py_info
            yield sse("normal", f"[INFO] Python {py_ver_str} confirmed ({py_binary}).")

            if not dry_run:
                op, busy = _claim_operation("setup", source)
                if busy:
                    yield sse("busy", f"[BUSY] Another operation is already running: {busy['name']} "
                                       f"(started via {busy['source']} at {_iso(busy['started_at'])}). "
                                       "Wait for it to finish or call check_operation.")
                    return

            cmd = ["sudo", "-n", spectrumscale_bin, "setup", "-s", server_ip]
            yield sse("info", f"$ {' '.join(cmd)}")
            rc = yield from stream_process(cmd, dry_run=dry_run, op=op)

            if rc == 0:
                yield sse_final_status(dry_run, "[OK] Installation service setup complete.")
                if op:
                    _release_operation(op, "success")
            else:
                yield sse("error", f"[ERROR] Setup exited with code {rc}.")
                if op:
                    _release_operation(op, "error")

        except Exception as exc:
            yield sse("error", f"[ERROR] Unexpected server error: {exc}")
            if op:
                _release_operation(op, "error")
        finally:
            if op is not None and op["status"] == "running":
                _release_operation(op, "error")
            yield sse("done", "")

    return sse_response(generate())


# ---------------------------------------------------------------------------
# Apply node configuration (spectrumscale node add)
# ---------------------------------------------------------------------------

@app.route("/api/stream/nodes", methods=["POST", "OPTIONS"])
def stream_nodes():
    if request.method == "OPTIONS":
        return "", 204
    body             = request.get_json(silent=True) or {}
    toolkit, _tk_err = resolve_path(body.get("toolkit", "").strip())
    nodes            = body.get("nodes", [])
    dry_run          = bool(body.get("dry_run", True))
    source           = request.headers.get("X-Scale-Client", "web")

    def generate():
        op = None
        try:
            if _tk_err:
                yield sse("error", f"[ERROR] Invalid toolkit path: {_tk_err}")
                return

            if not _sudo_isfile(toolkit):
                yield sse("error", f"[ERROR] spectrumscale binary not usable: {toolkit}")
                yield sse("error", f"[ERROR] {_diagnose_path(toolkit)}")
                return

            if not isinstance(nodes, list):
                yield sse("error", "[ERROR] Invalid node data.")
                return

            if not nodes:
                yield sse("error", "[ERROR] No nodes provided.")
                return

            if not dry_run:
                op, busy = _claim_operation("node-config", source)
                if busy:
                    yield sse("busy", f"[BUSY] Another operation is already running: {busy['name']} "
                                       f"(started via {busy['source']} at {_iso(busy['started_at'])}). "
                                       "Wait for it to finish or call check_operation.")
                    return

            role_flag_map = {
                "nsd": "-n", "manager": "-m", "quorum": "-q", "admin": "-a",
                "protocol": "-p", "gui": "-g", "ems": "-e", "callhome": "-c",
            }
            # Every node is tried even if an earlier one failed, but the
            # operation only counts as a success if all of them were added.
            failed = []
            for node in nodes:
                hostname = node.get("hostname", "")
                roles = node.get("roles", [])
                if not hostname:
                    yield sse("error", "[ERROR] Skipped a node that has no hostname.")
                    failed.append("a node with no hostname")
                    continue
                if not _VALID_HOSTNAME_RE.fullmatch(hostname):
                    yield sse("error", f"[ERROR] Invalid hostname: {hostname!r}")
                    return

                # Delete first so role changes take effect cleanly
                del_cmd = ["sudo", "-n", toolkit, "node", "delete", hostname]
                yield sse("info", f"$ {' '.join(del_cmd)}")
                # A failed delete is fine: the node may not be defined yet.
                was_defined = (yield from stream_process(del_cmd, dry_run=dry_run, op=op)) == 0

                role_flags = [role_flag_map[r] for r in roles if r in role_flag_map]
                add_cmd = ["sudo", "-n", toolkit, "node", "add", hostname] + role_flags
                yield sse("info", f"$ {' '.join(add_cmd)}")
                rc = yield from stream_process(add_cmd, dry_run=dry_run, op=op)
                if rc == 0:
                    yield sse_final_status(dry_run, f"[OK] Node {hostname} added.")
                else:
                    yield sse("error", f"[ERROR] Failed to add node {hostname} (exit code {rc}).")
                    failed.append(f"{hostname} (exit code {rc}"
                                  + (", and no longer in the cluster definition)" if was_defined else ")"))

            if failed:
                line = f"[ERROR] Node configuration finished with failures: {', '.join(failed)}."
                yield sse("error", line)
                _append_operation_line(op, line)
            else:
                yield sse_final_status(dry_run, "[OK] All node add commands completed.")
            if op:
                _release_operation(op, "error" if failed else "success")

        except Exception as exc:
            yield sse("error", f"[ERROR] Unexpected server error: {exc}")
            if op:
                _release_operation(op, "error")
        finally:
            # Safety net: any early `return` above that skipped the explicit
            # release (a validation failure discovered mid-loop, say) would
            # otherwise leave the slot stuck "running" forever, blocking
            # every future operation until the process restarts.
            if op is not None and op["status"] == "running":
                _release_operation(op, "error")
            yield sse("done", "")

    return sse_response(generate())


# ---------------------------------------------------------------------------
# Apply cluster GPFS configuration (spectrumscale config gpfs)
# ---------------------------------------------------------------------------

@app.route("/api/stream/config-gpfs")
def stream_config_gpfs():
    toolkit, _tk_err = resolve_path(request.args.get("toolkit", "").strip())
    flag    = request.args.get("flag", "").strip()
    value   = request.args.get("value", "").strip()

    def generate():
        try:
            if _tk_err:
                yield sse("error", f"[ERROR] Invalid toolkit path: {_tk_err}")
                return

            if not _sudo_isfile(toolkit):
                yield sse("error", f"[ERROR] spectrumscale binary not usable: {toolkit}")
                yield sse("error", f"[ERROR] {_diagnose_path(toolkit)}")
                return

            if not flag:
                yield sse("error", "[ERROR] No flag provided.")
                return

            if flag not in _ALLOWED_GPFS_FLAGS:
                yield sse("error", f"[ERROR] Unrecognised flag: {flag}")
                return

            cmd = ["sudo", "-n", toolkit, "config", "gpfs", flag]
            if value:
                cmd.append(value)

            yield sse("info", f"$ {' '.join(cmd)}")
            rc = yield from stream_process(cmd)

            if rc == 0:
                yield sse("success", f"[OK] config gpfs {flag} completed.")
            else:
                yield sse("error", f"[ERROR] config gpfs {flag} exited with code {rc}.")

        except Exception as exc:
            yield sse("error", f"[ERROR] Unexpected server error: {exc}")
        finally:
            yield sse("done", "")

    return sse_response(generate())


# ---------------------------------------------------------------------------
# Generic list helpers
# ---------------------------------------------------------------------------

def _run_cmd(cmd, timeout=30):
    """Run a command, return (stdout, returncode)."""
    try:
        result = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
        )
        return result.stdout, result.returncode
    except Exception as exc:
        return str(exc), 1


def _parse_table(output):
    """
    Parse a whitespace-aligned tabular output into a list of dicts.
    Assumes the first non-blank line is the header.
    """
    lines = [l for l in output.splitlines() if l.strip()]
    if not lines:
        return []
    # Find header: first line that looks like column titles (no colons)
    header_line = None
    header_idx = 0
    for i, line in enumerate(lines):
        if ':' not in line:
            header_line = line
            header_idx = i
            break
    if header_line is None:
        return []

    # Determine column start positions from header word positions
    headers = []
    col_starts = []
    pos = 0
    for word in header_line.split():
        idx = header_line.index(word, pos)
        headers.append(word.lower().replace(' ', '_'))
        col_starts.append(idx)
        pos = idx + len(word)

    rows = []
    for line in lines[header_idx + 1:]:
        if not line.strip() or line.startswith('-'):
            continue
        row = {}
        for j, (col, start) in enumerate(zip(headers, col_starts, strict=True)):
            end = col_starts[j + 1] if j + 1 < len(col_starts) else len(line)
            row[col] = line[start:end].strip() if start < len(line) else ''
        rows.append(row)
    return rows


def _parse_filesystem_table(output):
    """
    Parse `spectrumscale filesystem list`. Column titles contain spaces
    ("Default Data Replicas"), so the header is split on runs of two or more
    spaces and each data row on whitespace (no value contains a space).

    Returns a list of {title: value} dicts, empty only when the toolkit says no
    filesystem is configured. Raises ValueError for any output it cannot read,
    so a caller never has to substitute a value.
    """
    lines = [re.sub(r"^\[\s*\w+\s*\]", "", ln).strip() for ln in output.splitlines()]
    lines = [ln for ln in lines if ln]
    for i, line in enumerate(lines):
        titles = re.split(r"\s{2,}", line)
        if titles[0] == "Name" and len(titles) > 1:
            rows = []
            for row in lines[i + 1:]:
                values = row.split()
                if len(values) != len(titles):
                    raise ValueError(f"unreadable filesystem list row: {row!r}")
                rows.append(dict(zip(titles, values, strict=True)))
            if rows:
                return rows
            break
    if any("No file systems are configured" in ln for ln in lines):
        return []
    raise ValueError("unrecognized `filesystem list` output")


def _parse_kv(output):
    """
    Parse spectrumscale config output into a dict.

    Handles formats emitted by the installer toolkit:
      [INFO] GPFS cluster name: gpfscluster01          <- colon-separated
      [INFO] GPFS cluster name is zima.                <- "is <value>."
      [INFO] GPFS cluster name set to gpfscluster01    <- "set to" phrase
      [INFO] GPFS cluster name is set to gpfscluster01 <- "is set to" phrase
    Bracket prefixes like [INFO], [WARN] are stripped. Trailing periods removed.
    """
    result = {}
    bracket_prefix = re.compile(r'^\s*\[[\w\s]+\]\s*', re.IGNORECASE)
    # Matches "is set to", "set to", or bare "is" followed by a value
    value_phrase = re.compile(r'\s+(?:(?:is\s+)?set\s+to|is)\s+', re.IGNORECASE)

    for line in output.splitlines():
        line = bracket_prefix.sub('', line).strip()
        if not line:
            continue

        if ':' in line:
            k, _, v = line.partition(':')
            key = k.strip().lower().replace(' ', '_')
            result[key] = v.strip().rstrip('.')
        else:
            m = value_phrase.search(line)
            if m:
                k = line[:m.start()].strip().lower().replace(' ', '_')
                v = line[m.end():].strip().rstrip('.')
                result[k] = v

    return result


# ---------------------------------------------------------------------------
# List: nodes
# ---------------------------------------------------------------------------

@app.route("/api/list/nodes")
def list_nodes():
    toolkit, _tk_err = resolve_path(request.args.get("toolkit", "").strip())
    if _tk_err or not _sudo_isfile(toolkit):
        return jsonify({"ok": False, "error": _tk_err or _diagnose_path(toolkit)}), 400

    raw, rc = _run_cmd(["sudo", "-n", toolkit, "node", "list"])
    if rc != 0:
        return jsonify({"ok": False, "error": raw.strip(), "raw": raw})

    _INFO_RE = re.compile(r"^\[\s*\w+\s*\]\s?")

    # Strip [ INFO ] / [ WARN ] prefixes
    stripped = [_INFO_RE.sub("", ln) for ln in raw.splitlines()]

    # Find the first header line: starts with "GPFS" and contains "Admin" or "Quorum"
    header_idx = None
    for i, line in enumerate(stripped):
        if line.strip().upper().startswith("GPFS") and (
            "Admin" in line or "Quorum" in line or "admin" in line.lower()
        ):
            header_idx = i
            break

    nodes = []
    if header_idx is not None:
        header = stripped[header_idx]
        # Build column start positions from first header line words
        col_starts = {}
        pos = 0
        for word in header.split():
            idx = header.index(word, pos)
            col_starts[word.lower()] = idx
            pos = idx + len(word)

        # Map header keywords → role names (hostname is the "gpfs" column)
        role_map = {
            "admin":    "admin",
            "quorum":   "quorum",
            "manager":  "manager",
            "nsd":      "nsd",
            "protocol": "protocol",
            "callhome": "callhome",
            "gui":      "gui",
            "ems":      "ems",
        }
        hostname_col = col_starts.get("gpfs", 0)
        # Next col after gpfs gives the width of the hostname field
        sorted_cols = sorted(col_starts.values())
        hostname_end = sorted_cols[sorted_cols.index(hostname_col) + 1] if hostname_col in sorted_cols and sorted_cols.index(hostname_col) + 1 < len(sorted_cols) else hostname_col + 20

        _truthy = {"x", "yes", "true", "1"}
        # Skip the second header line (e.g. "Node   Node   Node   Server …") and blank lines
        for line in stripped[header_idx + 2:]:
            s = line.strip()
            if not s or s.startswith(("[", "-")):
                break  # end of node table
            hostname = line[hostname_col:hostname_end].strip()
            if not hostname:
                continue
            roles = []
            for kw, role in role_map.items():
                col = col_starts.get(kw)
                if col is None:
                    continue
                cell = line[col:col + 6].strip() if col < len(line) else ""
                if cell.lower() in _truthy:
                    roles.append(role)
            nodes.append({"hostname": hostname, "roles": roles})

    return jsonify({"ok": True, "raw": raw, "nodes": nodes})


# ---------------------------------------------------------------------------
# List: NSDs
# ---------------------------------------------------------------------------

@app.route("/api/list/nsds")
def list_nsds():
    toolkit, _tk_err = resolve_path(request.args.get("toolkit", "").strip())
    if _tk_err or not _sudo_isfile(toolkit):
        return jsonify({"ok": False, "error": _tk_err or _diagnose_path(toolkit)}), 400

    raw, rc = _run_cmd(["sudo", "-n", toolkit, "nsd", "list"])
    if rc != 0:
        return jsonify({"ok": False, "error": raw.strip(), "raw": raw})

    rows = _parse_table(raw)
    nsds = []
    for row in rows:
        disk = row.get("disk", row.get("device", row.get("path", ""))).strip()
        if not disk:
            continue
        nsd = {
            "disk":         disk,
            "server":       row.get("server", row.get("servers", row.get("primary_server", ""))).strip(),
            "backup":       row.get("backup", row.get("backup_server", "")).strip(),
            "failureGroup": row.get("fg", row.get("failuregroup", row.get("failure_group", ""))).strip(),
            "usage":        row.get("usage", "").strip(),
            "size":         row.get("size(gb)", row.get("size", "")).strip(),
        }
        missing = [k for k in ("server", "failureGroup", "usage") if not nsd[k]]
        if missing:
            return jsonify({"ok": False, "raw": raw,
                            "error": f"`nsd list` gave no {', '.join(missing)} for {disk}"})
        nsds.append(nsd)

    return jsonify({"ok": True, "raw": raw, "nsds": nsds})


# ---------------------------------------------------------------------------
# List: filesystems
# ---------------------------------------------------------------------------

@app.route("/api/list/filesystem")
def list_filesystem():
    toolkit, _tk_err = resolve_path(request.args.get("toolkit", "").strip())
    if _tk_err or not _sudo_isfile(toolkit):
        return jsonify({"ok": False, "error": _tk_err or _diagnose_path(toolkit)}), 400

    raw, rc = _run_cmd(["sudo", "-n", toolkit, "filesystem", "list"])
    if rc != 0:
        return jsonify({"ok": False, "error": raw.strip(), "raw": raw})

    try:
        filesystems = [{
            "name":                row["Name"],
            "mount":               row["Mountpoint"],
            "blocksize":           row["BlockSize"],
            "replication":         row["Default Data Replicas"],
            "metadataReplication": row["Default Metadata Replicas"],
        } for row in _parse_filesystem_table(raw)]
    except KeyError as exc:
        return jsonify({"ok": False, "raw": raw,
                        "error": f"`filesystem list` output has no {exc.args[0]!r} column"})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc), "raw": raw})

    return jsonify({"ok": True, "raw": raw, "filesystems": filesystems})


# ---------------------------------------------------------------------------
# List: Grafana Bridge
# ---------------------------------------------------------------------------

@app.route("/api/list/grafanabridge")
def list_grafanabridge():
    toolkit, _tk_err = resolve_path(request.args.get("toolkit", "").strip())
    if _tk_err or not _sudo_isfile(toolkit):
        return jsonify({"ok": False, "error": _tk_err or _diagnose_path(toolkit)}), 400

    raw, rc = _run_cmd(["sudo", "-n", toolkit, "grafanabridge", "list"])
    if rc != 0:
        return jsonify({"ok": False, "error": raw.strip(), "raw": raw})

    return jsonify({"ok": True, "raw": raw, "properties": _parse_kv(raw)})


# ---------------------------------------------------------------------------
# List: cluster config
# ---------------------------------------------------------------------------

@app.route("/api/list/config")
def list_config():
    toolkit, _tk_err = resolve_path(request.args.get("toolkit", "").strip())
    if _tk_err or not _sudo_isfile(toolkit):
        return jsonify({"ok": False, "error": _tk_err or _diagnose_path(toolkit)}), 400

    raw, rc = _run_cmd(["sudo", "-n", toolkit, "config", "gpfs", "--list"])
    if rc != 0:
        return jsonify({"ok": False, "error": raw.strip(), "raw": raw})

    kv = _parse_kv(raw)

    def _first(*keys, default=""):
        for k in keys:
            v = kv.get(k, "")
            if v and v.lower() != "none":
                return v
        return default

    config = {
        "cluster_name": _first(
            "gpfs_cluster_name", "cluster_name", "name",
        ),
        "rsh": _first(
            "remote_shell_command", "remote_shell_binary",
            "remote_shell", "remote_shell_path",
            default="/usr/bin/ssh",
        ),
        "rcp": _first(
            "remote_file_copy_command", "remote_file_copy_binary",
            "remote_file_copy", "remote_copy_command",
            default="/usr/bin/scp",
        ),
        "port_range": _first(
            "gpfs_daemon_communication_port_range",
            "ephemeral_port_range", "port_range",
            "tcp_port_range", "communication_port_range",
            default="60000-61000",
        ),
        "profile": _first(
            "gpfs_profile", "profile", "profile_name",
        ),
    }

    # Include the raw parsed keys for diagnostics
    return jsonify({"ok": True, "raw": raw, "config": config, "parsed_keys": list(kv.keys())})


# ---------------------------------------------------------------------------
# Config populate
# ---------------------------------------------------------------------------

@app.route("/api/stream/populate", methods=["POST", "OPTIONS"])
def stream_populate():
    if request.method == "OPTIONS":
        return "", 204
    body      = request.get_json(silent=True) or {}
    toolkit, _tk_err = resolve_path(body.get("toolkit", "").strip())
    node      = body.get("node", "").strip()
    skip_nsd  = body.get("skip_nsd", False)
    overwrite = bool(body.get("overwrite", False))
    dry_run   = bool(body.get("dry_run", True))
    source    = request.headers.get("X-Scale-Client", "web")

    def generate():
        op = None
        try:
            if _tk_err or not _sudo_isfile(toolkit):
                yield sse("error", f"[ERROR] Toolkit not usable: {_tk_err or _diagnose_path(toolkit)}")
                return
            if not node:
                yield sse("error", "[ERROR] Node is required.")
                return
            if not _VALID_HOSTNAME_RE.fullmatch(node):
                yield sse("error", f"[ERROR] Invalid node hostname: {node!r}")
                return
            if not dry_run:
                op, busy = _claim_operation("config-populate", source)
                if busy:
                    yield sse("busy", f"[BUSY] Another operation is already running: {busy['name']} "
                                       f"(started via {busy['source']} at {_iso(busy['started_at'])}). "
                                       "Wait for it to finish or call check_operation.")
                    return
            cmd = ["sudo", "-n", toolkit, "config", "populate", "-N", node]
            if skip_nsd:
                cmd += ["--skip", "nsd"]
            yield sse("info", f"$ {' '.join(cmd)}")
            # The toolkit prompts for confirmation when a cluster definition
            # already exists — answer from the Overwrite checkbox so the
            # process can never sit waiting on invisible interactive input.
            answer = "y\n" if overwrite else "n\n"
            # A declined prompt makes the toolkit exit 0 without importing
            # anything, so the exit code alone cannot be trusted.
            output = stream_process(cmd, stdin_text=answer, dry_run=dry_run, op=op)
            skipped = False
            while True:
                try:
                    chunk = next(output)
                except StopIteration as stop:
                    rc = stop.value
                    break
                skipped = skipped or "will not be populated" in chunk
                yield chunk
            if rc == 0 and skipped:
                for line in ("[ERROR] Nothing was imported: a cluster definition already exists "
                             "and the toolkit was told to keep it.",
                             "[ERROR] Enable 'Overwrite existing cluster definition' and run it again "
                             "(`spectrumscale setup` creates a definition, so this applies after setup too)."):
                    yield sse("error", line)
                    _append_operation_line(op, line)
                if op:
                    _release_operation(op, "error")
            elif rc == 0:
                yield sse_final_status(dry_run, "[OK] Cluster definition populated successfully.")
                if op:
                    _release_operation(op, "success")
            elif not overwrite:
                yield sse("error", f"[ERROR] config populate exited with code {rc}.")
                yield sse("warn", "[WARN] A cluster definition may already exist — enable "
                                  "'Overwrite existing cluster definition' to replace it.")
                if op:
                    _release_operation(op, "error")
            else:
                yield sse("error", f"[ERROR] config populate exited with code {rc}.")
                if op:
                    _release_operation(op, "error")
        except Exception as exc:
            yield sse("error", f"[ERROR] {exc}")
            if op:
                _release_operation(op, "error")
        finally:
            if op is not None and op["status"] == "running":
                _release_operation(op, "error")
            yield sse("done", "")

    return sse_response(generate())


# ---------------------------------------------------------------------------
# Shared helpers for callhome / perfmon / fileaudit (used by both individual
# endpoints and apply-cluster-config)
# ---------------------------------------------------------------------------

def _gen_callhome(toolkit, enable, dry_run=False, op=None):
    action = "enable" if enable else "disable"
    cmd = ["sudo", "-n", toolkit, "callhome", action]
    yield sse("info", f"$ {' '.join(cmd)}")
    rc = yield from stream_process(cmd, dry_run=dry_run, op=op)
    if rc == 0:
        yield sse_final_status(dry_run, f"[OK] Call Home {action}d.")
    else:
        yield sse("error", f"[ERROR] callhome {action} exited with code {rc}.")
    return rc == 0


def _gen_grafanabridge(toolkit, enable, dry_run=False, op=None):
    action = "enable" if enable else "disable"
    cmd = ["sudo", "-n", toolkit, "grafanabridge", action]
    yield sse("info", f"$ {' '.join(cmd)}")
    rc = yield from stream_process(cmd, dry_run=dry_run, op=op)
    if rc == 0:
        msg = f"[OK] Grafana Bridge {action}d in the cluster definition."
        if enable:
            msg += (" Run install to install it on the pmcollector node"
                    " (IBM's docs say it then needs manual configuration).")
        yield sse_final_status(dry_run, msg)
    else:
        yield sse("error", f"[ERROR] grafanabridge {action} exited with code {rc}.")
    return rc == 0


def _gen_perfmon(toolkit, enable, dry_run=False, op=None):
    pm_flag = "on" if enable else "off"
    cmd = ["sudo", "-n", toolkit, "config", "perfmon", "-r", pm_flag]
    yield sse("info", f"$ {' '.join(cmd)}")
    rc = yield from stream_process(cmd, dry_run=dry_run, op=op)
    if rc == 0:
        yield sse_final_status(dry_run, f"[OK] Performance monitoring {pm_flag}.")
    else:
        yield sse("error", f"[ERROR] config perfmon exited with code {rc}.")
    return rc == 0


def _gen_fileaudit(toolkit, enable, logfs="", dry_run=False, op=None):
    if logfs and not _VALID_GPFS_NAME_RE.fullmatch(logfs):
        yield sse("error", f"[ERROR] Invalid log filesystem name: {logfs!r}")
        return False
    if enable:
        cmd = ["sudo", "-n", toolkit, "fileauditlogging", "enable"]
        if logfs:
            cmd += ["--log-fileset", logfs]
    else:
        cmd = ["sudo", "-n", toolkit, "fileauditlogging", "disable"]
    yield sse("info", f"$ {' '.join(cmd)}")
    rc = yield from stream_process(cmd, dry_run=dry_run, op=op)
    if rc == 0:
        yield sse_final_status(dry_run, f"[OK] File audit logging {'enabled' if enable else 'disabled'}.")
    else:
        yield sse("error", f"[ERROR] fileauditlogging exited with code {rc}.")
    return rc == 0


# ---------------------------------------------------------------------------
# Call Home enable / disable
# ---------------------------------------------------------------------------

@app.route("/api/stream/callhome", methods=["POST", "OPTIONS"])
def stream_callhome():
    """
    `spectrumscale callhome enable|disable` — its own endpoint since
    start_cluster_config_apply's `callhome` flag only ever enables call
    home as part of a broader config-apply; there was previously no way
    to actually disable it (needed, for instance, to satisfy
    `install --precheck`'s FATAL when call home is enabled by default
    but never configured).
    """
    if request.method == "OPTIONS":
        return "", 204
    body    = request.get_json(silent=True) or {}
    toolkit, _tk_err = resolve_path(body.get("toolkit", "").strip())
    enable  = bool(body.get("enable", False))
    dry_run = bool(body.get("dry_run", True))
    source  = request.headers.get("X-Scale-Client", "web")

    def generate():
        op = None
        try:
            if _tk_err or not _sudo_isfile(toolkit):
                yield sse("error", f"[ERROR] Toolkit not usable: {_tk_err or _diagnose_path(toolkit)}")
                return
            if not dry_run:
                op, busy = _claim_operation("callhome", source)
                if busy:
                    yield sse("busy", f"[BUSY] Another operation is already running: {busy['name']} "
                                       f"(started via {busy['source']} at {_iso(busy['started_at'])}). "
                                       "Wait for it to finish or call check_operation.")
                    return
            # Inlined rather than reusing _gen_callhome (used elsewhere by
            # cluster-config-apply) so rc is checked here directly — that
            # shared helper doesn't return rc to its caller, which is fine
            # for cluster-config-apply's own best-effort handling but would
            # make this single-purpose endpoint always report "success"
            # regardless of the actual exit code.
            action = "enable" if enable else "disable"
            cmd = ["sudo", "-n", toolkit, "callhome", action]
            yield sse("info", f"$ {' '.join(cmd)}")
            rc = yield from stream_process(cmd, dry_run=dry_run, op=op)
            if rc == 0:
                yield sse_final_status(dry_run, f"[OK] Call Home {action}d.")
                if op:
                    _release_operation(op, "success")
            else:
                yield sse("error", f"[ERROR] callhome {action} exited with code {rc}.")
                if op:
                    _release_operation(op, "error")
        except Exception as exc:
            yield sse("error", f"[ERROR] {exc}")
            if op:
                _release_operation(op, "error")
        finally:
            if op is not None and op["status"] == "running":
                _release_operation(op, "error")
            yield sse("done", "")

    return sse_response(generate())


# ---------------------------------------------------------------------------
# Grafana Bridge enable / disable
# ---------------------------------------------------------------------------

@app.route("/api/stream/grafanabridge", methods=["POST", "OPTIONS"])
def stream_grafanabridge():
    """
    `spectrumscale grafanabridge enable|disable` — stages the Grafana
    Bridge (gpfs.grafana-bridge) in the cluster definition. Like the
    `enable nfs|smb|s3` protocol flags, this only stages the setting;
    the bridge is installed on the pmcollector node by the next
    `install` run (per IBM's 6.0.1 docs; `deploy` does not install
    it), not by this call.
    """
    if request.method == "OPTIONS":
        return "", 204
    body    = request.get_json(silent=True) or {}
    toolkit, _tk_err = resolve_path(body.get("toolkit", "").strip())
    enable  = bool(body.get("enable", False))
    dry_run = bool(body.get("dry_run", True))
    source  = request.headers.get("X-Scale-Client", "web")

    def generate():
        op = None
        try:
            if _tk_err or not _sudo_isfile(toolkit):
                yield sse("error", f"[ERROR] Toolkit not usable: {_tk_err or _diagnose_path(toolkit)}")
                return
            if not dry_run:
                op, busy = _claim_operation("grafanabridge", source)
                if busy:
                    yield sse("busy", f"[BUSY] Another operation is already running: {busy['name']} "
                                       f"(started via {busy['source']} at {_iso(busy['started_at'])}). "
                                       "Wait for it to finish or call check_operation.")
                    return
            # Inlined rather than reusing _gen_grafanabridge (used by
            # apply-cluster-config) so rc is checked here directly — see
            # the identical note on stream_callhome above.
            action = "enable" if enable else "disable"
            cmd = ["sudo", "-n", toolkit, "grafanabridge", action]
            yield sse("info", f"$ {' '.join(cmd)}")
            rc = yield from stream_process(cmd, dry_run=dry_run, op=op)
            if rc == 0:
                msg = f"[OK] Grafana Bridge {action}d in the cluster definition."
                if enable:
                    msg += (" Run install to install it on the pmcollector node"
                            " (IBM's docs say it then needs manual configuration).")
                yield sse_final_status(dry_run, msg)
                if op:
                    _release_operation(op, "success")
            else:
                yield sse("error", f"[ERROR] grafanabridge {action} exited with code {rc}.")
                if op:
                    _release_operation(op, "error")
        except Exception as exc:
            yield sse("error", f"[ERROR] {exc}")
            if op:
                _release_operation(op, "error")
        finally:
            if op is not None and op["status"] == "running":
                _release_operation(op, "error")
            yield sse("done", "")

    return sse_response(generate())


# ---------------------------------------------------------------------------
# Performance monitoring enable / disable
# ---------------------------------------------------------------------------

@app.route("/api/stream/perfmon")
def stream_perfmon():
    toolkit, _tk_err = resolve_path(request.args.get("toolkit", "").strip())
    enable  = request.args.get("enable", "false").lower() in ("true", "1", "yes")

    def generate():
        try:
            if _tk_err or not _sudo_isfile(toolkit):
                yield sse("error", f"[ERROR] Toolkit not usable: {_tk_err or _diagnose_path(toolkit)}")
                return
            yield from _gen_perfmon(toolkit, enable)
        except Exception as exc:
            yield sse("error", f"[ERROR] {exc}")
        finally:
            yield sse("done", "")

    return sse_response(generate())


# ---------------------------------------------------------------------------
# File audit logging enable / disable
# ---------------------------------------------------------------------------

@app.route("/api/stream/fileaudit")
def stream_fileaudit():
    toolkit, _tk_err = resolve_path(request.args.get("toolkit", "").strip())
    enable  = request.args.get("enable", "false").lower() in ("true", "1", "yes")
    logfs   = request.args.get("logfs", "").strip()

    def generate():
        try:
            if _tk_err or not _sudo_isfile(toolkit):
                yield sse("error", f"[ERROR] Toolkit not usable: {_tk_err or _diagnose_path(toolkit)}")
                return
            yield from _gen_fileaudit(toolkit, enable, logfs)
        except Exception as exc:
            yield sse("error", f"[ERROR] {exc}")
        finally:
            yield sse("done", "")

    return sse_response(generate())


# ---------------------------------------------------------------------------
# Apply all cluster config commands in one stream
# ---------------------------------------------------------------------------

@app.route("/api/stream/apply-cluster-config", methods=["POST", "OPTIONS"])
def stream_apply_cluster_config():
    if request.method == "OPTIONS":
        return "", 204
    body = request.get_json(silent=True) or {}
    toolkit, _tk_err = resolve_path(body.get("toolkit", "").strip())

    gpfs_flags       = body.get("gpfs_flags", [])   # list of {flag, value}
    callhome_on      = body.get("callhome", False)
    perfmon_on       = body.get("perfmon", True)
    perfmon_node     = body.get("perfmon_node", "")
    fileaudit_on     = body.get("fileaudit", False)
    fileaudit_fs     = body.get("fileaudit_fs", "")
    grafanabridge_on = body.get("grafana_bridge")    # None: leave the definition as it is
    dry_run          = bool(body.get("dry_run", True))
    source       = request.headers.get("X-Scale-Client", "web")

    def generate():
        op = None
        try:
            if _tk_err or not _sudo_isfile(toolkit):
                yield sse("error", f"[ERROR] Toolkit not usable: {_tk_err or _diagnose_path(toolkit)}")
                return
            if perfmon_node:
                yield sse("error", "[ERROR] perfmon_node is not supported: the toolkit's `config perfmon` "
                                   "accepts only -r on|off (it rejects -N), and places the collector itself. "
                                   "Omit perfmon_node.")
                return

            if not dry_run:
                op, busy = _claim_operation("cluster-config-apply", source)
                if busy:
                    yield sse("busy", f"[BUSY] Another operation is already running: {busy['name']} "
                                       f"(started via {busy['source']} at {_iso(busy['started_at'])}). "
                                       "Wait for it to finish or call check_operation.")
                    return

            # Every step runs even if an earlier one failed, but the operation
            # only counts as a success if all of them did.
            failed = []

            # config gpfs flags
            for entry in gpfs_flags:
                flag  = entry.get("flag", "")
                value = entry.get("value", "")
                if not flag:
                    continue
                if flag not in _ALLOWED_GPFS_FLAGS:
                    yield sse("error", f"[ERROR] Unrecognised flag: {flag}")
                    return
                cmd = ["sudo", "-n", toolkit, "config", "gpfs", flag]
                if value:
                    cmd.append(value)
                yield sse("info", f"$ {' '.join(cmd)}")
                rc = yield from stream_process(cmd, dry_run=dry_run, op=op)
                if rc == 0:
                    yield sse_final_status(dry_run, f"[OK] config gpfs {flag} completed.")
                else:
                    yield sse("error", f"[ERROR] config gpfs {flag} exited with code {rc}.")
                    failed.append(f"config gpfs {flag}")

            # callhome
            if not (yield from _gen_callhome(toolkit, callhome_on, dry_run=dry_run, op=op)):
                failed.append("callhome")

            # perfmon
            if not (yield from _gen_perfmon(toolkit, perfmon_on, dry_run=dry_run, op=op)):
                failed.append("config perfmon")

            # fileaudit
            if not (yield from _gen_fileaudit(toolkit, fileaudit_on, fileaudit_fs, dry_run=dry_run, op=op)):
                failed.append("fileauditlogging")

            # grafana bridge
            if grafanabridge_on is not None:
                if not (yield from _gen_grafanabridge(toolkit, grafanabridge_on, dry_run=dry_run, op=op)):
                    failed.append("grafanabridge")

            if failed:
                line = f"[ERROR] Cluster configuration finished with failures: {', '.join(failed)}."
                yield sse("error", line)
                _append_operation_line(op, line)
            if op:
                _release_operation(op, "error" if failed else "success")

        except Exception as exc:
            yield sse("error", f"[ERROR] {exc}")
            if op:
                _release_operation(op, "error")
        finally:
            if op is not None and op["status"] == "running":
                _release_operation(op, "error")
            yield sse("done", "")

    return sse_response(generate())


# ---------------------------------------------------------------------------
# Create a file-backed simulated NSD (truncate or fallocate)
# ---------------------------------------------------------------------------

_VALID_NSD_SIZE_RE  = re.compile(r'^\d+(\.\d+)?[KMGT]B?$', re.IGNORECASE)
_VALID_FILENAME_RE  = re.compile(r'^[A-Za-z0-9._-]{1,64}$')
_SAFE_PATH_RE       = re.compile(r'^[/a-zA-Z0-9_.:-]+$')
_VALID_NSD_USAGE    = {"dataAndMetadata", "dataOnly", "metadataOnly", "descOnly", "logOnly"}

@app.route("/api/stream/fake-nsd")
def stream_fake_nsd():
    directory, _dir_err = resolve_path(request.args.get("dir", "/ibm/nsd").strip())
    name     = request.args.get("name", "nsd0.img").strip()
    size     = request.args.get("size", "8G").strip()
    tool     = request.args.get("tool", "truncate").strip()
    node     = request.args.get("node", "").strip()
    ssh_user = request.args.get("ssh_user", "root").strip()

    def generate():
        try:
            if _dir_err:
                yield sse("error", f"[ERROR] Invalid directory: {_dir_err}")
                return
            if not _VALID_FILENAME_RE.fullmatch(name):
                yield sse("error", f"[ERROR] Invalid filename: {name!r}")
                return
            if not _VALID_NSD_SIZE_RE.fullmatch(size):
                yield sse("error", f"[ERROR] Invalid size '{size}'. Use a number with suffix, e.g. 8G, 100M, 1T.")
                return
            if tool not in ("truncate", "fallocate"):
                yield sse("error", f"[ERROR] Unknown tool '{tool}'. Use 'truncate' or 'fallocate'.")
                return
            if node and not _VALID_GPFS_NAME_RE.fullmatch(node):
                yield sse("error", f"[ERROR] Invalid node hostname: {node!r}")
                return
            if ssh_user and not _VALID_SSH_USER_RE.fullmatch(ssh_user):
                yield sse("error", f"[ERROR] Invalid SSH user: {ssh_user!r}")
                return

            filepath = os.path.join(directory, name)

            if node:
                # Run commands remotely via SSH
                remote_cmd = (
                    f"sudo mkdir -p {shlex.quote(directory)} && "
                    + (f"sudo truncate -s {shlex.quote(size)} {shlex.quote(filepath)}"
                       if tool == "truncate"
                       else f"sudo fallocate -l {shlex.quote(size)} {shlex.quote(filepath)}")
                )
                cmd = ["ssh", "-o", "StrictHostKeyChecking=accept-new", *_SSH_OPTS,
                       f"{ssh_user}@{node}", remote_cmd]
                yield sse("info", f"$ ssh {ssh_user}@{node} \"{remote_cmd}\"")
                rc = yield from stream_process(cmd, timeout=60)
                if rc != 0:
                    yield sse("error", f"[ERROR] Remote command failed (exit {rc}).")
                    return
            else:
                # Run locally on the installer node
                cmd = ["sudo", "-n", "mkdir", "-p", directory]
                yield sse("info", f"$ {' '.join(cmd)}")
                rc = yield from stream_process(cmd)
                if rc != 0:
                    yield sse("error", f"[ERROR] mkdir failed (exit {rc}).")
                    return

                if tool == "truncate":
                    cmd = ["sudo", "-n", "truncate", "-s", size, filepath]
                else:
                    cmd = ["sudo", "-n", "fallocate", "-l", size, filepath]
                yield sse("info", f"$ {' '.join(cmd)}")
                rc = yield from stream_process(cmd)
                if rc != 0:
                    yield sse("error", f"[ERROR] {tool} failed (exit {rc}).")
                    return

            yield sse("success", f"[OK] Created {filepath}")
            yield sse("nsd-path", filepath)

        except Exception as exc:
            yield sse("error", f"[ERROR] {exc}")
        finally:
            yield sse("done", "")

    return sse_response(generate())


# ---------------------------------------------------------------------------
# Add NSDs via stanza file
# ---------------------------------------------------------------------------

def _nsd_pool_usage_error(usage, pool):
    """
    GPFS rule: metadata can only live in the system pool, so a non-system
    pool may only hold dataOnly NSDs. Returns a description of the
    violation, or None if the combination is valid. Catches the invalid
    combination up front rather than after the toolkit connects.
    """
    if pool and pool.lower() != "system" and usage != "dataOnly":
        return (f"pool {pool!r} is not the system pool, so usage must be dataOnly "
                f"(got {usage!r}). Metadata can only live in the system pool.")
    return None


def _build_nsd_add_cmd(toolkit, index, nsd):
    """
    Validate one NSD entry and build its `spectrumscale nsd add` argv.
    index is 1-based, used only in error messages. Returns (cmd, None) on
    success, or (None, error_message) if the entry fails validation.

    spectrumscale nsd add flags: -p primary, -s secondary (comma list), -u
    usage, -fg failure group, -po pool, -fs filesystem. There is NO size
    flag — the toolkit reads the device itself. -f/-t are never emitted
    (ambiguous with -fs/-fg), and -s is the secondary server list, not size.
    """
    disk          = str(nsd.get("disk", "")).strip()
    server        = str(nsd.get("server", "")).strip()
    backups       = [str(b).strip() for b in nsd.get("backups", []) if str(b).strip()]
    usage         = str(nsd.get("usage", "dataAndMetadata")).strip()
    failure_group = str(nsd.get("failureGroup", "1")).strip()
    pool          = str(nsd.get("pool", "")).strip()
    filesystem    = str(nsd.get("filesystem", "")).strip()

    # Usage is optional (omitted in GUI-filesystem mode, where the Scale
    # GUI sets usage/pool when it builds the filesystem).
    if usage and usage not in _VALID_NSD_USAGE:
        return None, f"NSD {index}: invalid usage {usage!r}. Must be one of: {', '.join(sorted(_VALID_NSD_USAGE))}"
    if not disk or not _VALID_DEVICE_PATH_RE.fullmatch(disk):
        return None, f"NSD {index}: invalid disk path {disk!r}"
    if not server or not _VALID_HOSTNAME_RE.fullmatch(server):
        return None, f"NSD {index}: invalid server hostname {server!r}"
    for b in backups:
        if not _VALID_HOSTNAME_RE.fullmatch(b):
            return None, f"NSD {index}: invalid backup server hostname {b!r}"
    if len(backups) > 7:
        return None, f"NSD {index}: maximum 7 backup servers allowed"
    # Failure group is optional (omitted in GUI-filesystem mode); validate
    # only when provided.
    if failure_group and not re.fullmatch(r'\d+', failure_group):
        return None, f"NSD {index}: invalid failure group {failure_group!r}"
    if pool and not _VALID_GPFS_NAME_RE.fullmatch(pool):
        return None, f"NSD {index}: invalid pool name {pool!r}"
    if filesystem and not _VALID_GPFS_NAME_RE.fullmatch(filesystem):
        return None, f"NSD {index}: invalid filesystem name {filesystem!r}"
    pool_err = _nsd_pool_usage_error(usage, pool)
    if pool_err:
        return None, f"NSD {index}: {pool_err}"

    cmd = ["sudo", "-n", toolkit, "nsd", "add", "-p", server]
    if backups:
        cmd += ["-s", ",".join(backups)]
    if usage:
        cmd += ["-u", usage]
    if failure_group:
        cmd += ["-fg", failure_group]
    if pool and pool.lower() != "system":  # system is the default pool
        cmd += ["-po", pool]
    if filesystem:
        cmd += ["-fs", filesystem]
    cmd.append(disk)

    return cmd, None


@app.route("/api/stream/nsd-add", methods=["POST"])
def stream_nsd_add():
    data    = request.get_json(force=True, silent=True) or {}
    toolkit, _tk_err = resolve_path(data.get("toolkit", "").strip())
    nsds    = data.get("nsds", [])
    dry_run = bool(data.get("dry_run", True))
    source  = request.headers.get("X-Scale-Client", "web")

    def generate():
        op = None
        try:
            if _tk_err or not _sudo_isfile(toolkit):
                yield sse("error", f"[ERROR] Toolkit not usable: {_tk_err or _diagnose_path(toolkit)}")
                return
            if not nsds:
                yield sse("error", "[ERROR] No NSDs provided.")
                return

            if not dry_run:
                op, busy = _claim_operation("nsd-add", source)
                if busy:
                    yield sse("busy", f"[BUSY] Another operation is already running: {busy['name']} "
                                       f"(started via {busy['source']} at {_iso(busy['started_at'])}). "
                                       "Wait for it to finish or call check_operation.")
                    return

            for i, nsd in enumerate(nsds):
                cmd, err = _build_nsd_add_cmd(toolkit, i + 1, nsd)
                if err:
                    yield sse("error", f"[ERROR] {err}")
                    return

                yield sse("info", f"$ {' '.join(cmd)}")
                rc = yield from stream_process(cmd, dry_run=dry_run, op=op)
                if rc != 0:
                    disk = str(nsd.get("disk", "")).strip()
                    yield sse("error", f"[ERROR] nsd add failed for {disk} (exit {rc}).")
                    return

            yield sse_final_status(dry_run, f"[OK] {len(nsds)} NSD(s) added to cluster definition.")
            if op:
                _release_operation(op, "success")

        except Exception as exc:
            yield sse("error", f"[ERROR] {exc}")
            if op:
                _release_operation(op, "error")
        finally:
            if op is not None and op["status"] == "running":
                _release_operation(op, "error")
            yield sse("done", "")

    return sse_response(generate())


@app.route("/api/stream/nsd-clear", methods=["POST", "OPTIONS"])
def stream_nsd_clear():
    """
    `spectrumscale nsd clear -f` — wipes the toolkit's entire staged NSD
    list in one shot (verified against a real `nsd clear -h`: takes only
    -f/--force to skip its own interactive confirmation, no NSD names or
    other arguments). This is the toolkit's *staged cluster definition*,
    the same thing node add/delete edit — it does not touch the live GPFS
    filesystem or the disks themselves, matching how node delete+add above
    only ever edits that same staged config, not the live cluster.
    """
    if request.method == "OPTIONS":
        return "", 204
    body = request.get_json(silent=True) or {}
    toolkit, _tk_err = resolve_path(body.get("toolkit", "").strip())
    dry_run = bool(body.get("dry_run", True))
    source  = request.headers.get("X-Scale-Client", "web")

    def generate():
        op = None
        try:
            if _tk_err or not _sudo_isfile(toolkit):
                yield sse("error", f"[ERROR] Toolkit not usable: {_tk_err or _diagnose_path(toolkit)}")
                return

            if not dry_run:
                op, busy = _claim_operation("nsd-clear", source)
                if busy:
                    yield sse("busy", f"[BUSY] Another operation is already running: {busy['name']} "
                                       f"(started via {busy['source']} at {_iso(busy['started_at'])}). "
                                       "Wait for it to finish or call check_operation.")
                    return

            cmd = ["sudo", "-n", toolkit, "nsd", "clear", "-f"]
            yield sse("info", f"$ {' '.join(cmd)}")
            rc = yield from stream_process(cmd, dry_run=dry_run, op=op)
            if rc == 0:
                yield sse_final_status(dry_run, "[OK] NSD configuration cleared.")
                if op:
                    _release_operation(op, "success")
            else:
                yield sse("error", f"[ERROR] nsd clear exited with code {rc}.")
                if op:
                    _release_operation(op, "error")
        except Exception as exc:
            yield sse("error", f"[ERROR] {exc}")
            if op:
                _release_operation(op, "error")
        finally:
            if op is not None and op["status"] == "running":
                _release_operation(op, "error")
            yield sse("done", "")

    return sse_response(generate())


# ---------------------------------------------------------------------------
# Test SSH connectivity + GPFS state on a remote node
# ---------------------------------------------------------------------------

@app.route("/api/stream/test-connection")
def stream_test_connection():
    node = request.args.get("node", "").strip()
    # user/port are optional and NOT defaulted: forcing root@:22 overrode the
    # ssh config that every other SSH-based endpoint (list_devices, format_disk)
    # relies on, and failed outright where the nodes' sshd is on another port
    # (TechZone nodes use 2223) — found live.
    user = request.args.get("user", "").strip()
    port = request.args.get("port", "").strip()

    def generate():
        try:
            if not node:
                yield sse("error", "[ERROR] Node is required.")
                return
            if not _VALID_HOSTNAME_RE.fullmatch(node):
                yield sse("error", f"[ERROR] Invalid node hostname: {node!r}")
                return
            if user and not _VALID_SSH_USER_RE.fullmatch(user):
                yield sse("error", f"[ERROR] Invalid SSH user: {user!r}")
                return
            if port and (not port.isdigit() or not (1 <= int(port) <= 65535)):
                yield sse("error", f"[ERROR] Invalid port: {port!r}")
                return
            # sudo elevates the local ssh client to root before it connects —
            # see stream_list_devices for why. The target login is still
            # whatever was entered (root by default, matching GPFS's
            # root-to-root SSH trust); sudo just unlocks root's own key.
            target = f"{user}@{node}" if user else node
            port_args = ["-p", port] if port else []
            ssh_base = ["sudo", "-n", "ssh", "-o", "StrictHostKeyChecking=accept-new",
                        *_SSH_OPTS, *port_args, target]
            shown = "sudo ssh " + " ".join([*port_args, target])

            # Reachability first, with a command that cannot fail on the
            # remote side. A remote command's own exit status (ssh passes it
            # through) is not an SSH failure — mmgetstate exits non-zero on a
            # node where GPFS isn't installed or running, which this endpoint
            # used to report as "SSH connection failed" even though SSH was
            # fine (list_devices reached the same nodes).
            yield sse("info", f"$ {shown} true")
            stdout, rc = _run_cmd([*ssh_base, "true"], timeout=15)
            for line in stdout.splitlines():
                if line.strip():
                    yield sse("normal", line)
            if rc != 0:
                yield sse("error", f"[ERROR] SSH connection to {node} failed (exit {rc}).")
                return
            yield sse("success", f"[OK] SSH connection to {node} successful.")

            # Full path: a non-interactive ssh session doesn't source the
            # profile that puts MMFS_BIN on PATH, so a bare "mmgetstate"
            # fails with "command not found" — confirmed live.
            mmgetstate = f"{MMFS_BIN}/mmgetstate"
            yield sse("info", f"$ {shown} {mmgetstate} -a")
            stdout, rc = _run_cmd([*ssh_base, mmgetstate, "-a"], timeout=30)
            for line in stdout.splitlines():
                if line.strip():
                    yield sse("normal", line)
            if rc != 0:
                yield sse("warn", f"[WARN] SSH works, but `mmgetstate -a` on {node} exited {rc} — "
                                  "GPFS may not be installed or running there.")
                return
            if "active" in stdout.lower():
                yield sse("success", "[OK] GPFS is running on target node.")
            else:
                yield sse("warn", "[WARN] GPFS does not appear to be active on target node.")
        except Exception as exc:
            yield sse("error", f"[ERROR] {exc}")
        finally:
            yield sse("done", "")

    return sse_response(generate())


# ---------------------------------------------------------------------------
# List block devices on a remote node via SSH (lsblk)
# ---------------------------------------------------------------------------

# lsblk -P emits one line of KEY="value" pairs per device; parse them safely
# without shelling out to eval. Values never contain a literal '"'.
_LSBLK_PAIR_RE = re.compile(r'(\w+)="([^"]*)"')

# Device types worth offering as NSD candidates. Whole disks and partitions;
# never loop/rom/lvm system volumes.
_NSD_CANDIDATE_TYPES = frozenset({"disk", "part"})


def _parse_lsblk_line(line):
    """Parse one `lsblk -P` line of KEY="value" pairs into a dict."""
    return {m.group(1): m.group(2) for m in _LSBLK_PAIR_RE.finditer(line)}


@app.route("/api/stream/list-devices")
def stream_list_devices():
    node = request.args.get("node", "").strip()

    def generate():
        try:
            if not node:
                yield sse("error", "[ERROR] Node is required.")
                return
            if not _VALID_HOSTNAME_RE.fullmatch(node):
                yield sse("error", f"[ERROR] Invalid node hostname: {node!r}")
                return
            # sudo elevates the local ssh client to root before it connects —
            # GPFS clusters rely on passwordless root-to-root SSH trust, and
            # the webserver's own user generally isn't authorized on target
            # nodes, only root's key is. Running lsblk as root also fills in
            # FSTYPE/MODEL that are hidden from unprivileged callers.
            lsblk_args = ["lsblk", "-b", "-P", "-o",
                          "NAME,SIZE,TYPE,FSTYPE,MOUNTPOINT,MODEL"]
            cmd = ["sudo", "-n", "ssh", "-o", "StrictHostKeyChecking=accept-new",
                   *_SSH_OPTS, node, *lsblk_args]
            yield sse("info", f"$ sudo ssh {node} {' '.join(lsblk_args)}")
            # Run synchronously — lsblk output is a handful of short lines,
            # fully parsed below into structured device records.
            stdout, rc = _run_cmd(cmd, timeout=25)
            for line in stdout.splitlines():
                if line.strip():
                    yield sse("normal", line)
            if rc != 0:
                yield sse("error", f"[ERROR] SSH to {node} failed with code {rc}.")
                return
            devices = []
            for line in stdout.splitlines():
                if not line.strip():
                    continue
                d = _parse_lsblk_line(line)
                if d.get("TYPE") not in _NSD_CANDIDATE_TYPES:
                    continue
                try:
                    size_bytes = int(d.get("SIZE", "0") or "0")
                except ValueError:
                    yield sse("warn", f"[WARN] Could not read the size of {d.get('NAME', '?')} "
                                      f"({d.get('SIZE')!r}); reporting it as 0.")
                    size_bytes = 0
                fstype = d.get("FSTYPE", "")
                mount  = d.get("MOUNTPOINT", "")
                devices.append({
                    "name":       d.get("NAME", ""),
                    "sizeBytes":  size_bytes,
                    "type":       d.get("TYPE", ""),
                    "fstype":     fstype,
                    "mountpoint": mount,
                    "model":      d.get("MODEL", "").strip(),
                    # A device carrying a filesystem or an active mount is in
                    # use — the client marks these unselectable so a running
                    # OS/data disk can't be wiped by accident.
                    "inUse":      bool(fstype or mount),
                })
            yield sse("devices", json.dumps(devices))
        except Exception as exc:
            yield sse("error", f"[ERROR] {exc}")
        finally:
            yield sse("done", "")

    return sse_response(generate())


@app.route("/api/stream/format-disk", methods=["POST", "OPTIONS"])
def stream_format_disk():
    if request.method == "OPTIONS":
        return "", 204
    body = request.get_json(silent=True) or {}
    node = (body.get("node") or "").strip()
    device = (body.get("device") or "").strip()
    dry_run = bool(body.get("dry_run", True))
    source = request.headers.get("X-Scale-Client", "web")

    def generate():
        op = None
        try:
            if not node or not _VALID_HOSTNAME_RE.fullmatch(node):
                yield sse("error", f"[ERROR] Invalid node: {node!r}")
                return
            if not device or not _VALID_DEVICE_PATH_RE.fullmatch(device):
                yield sse("error", f"[ERROR] Invalid device path: {device!r}")
                return

            if not dry_run:
                op, busy = _claim_operation("format-disk", source)
                if busy:
                    yield sse("busy", f"[BUSY] Another operation is already running: {busy['name']} "
                                       f"(started via {busy['source']} at {_iso(busy['started_at'])}). "
                                       "Wait for it to finish or call check_operation.")
                    return

            # sudo elevates the local ssh client to root before it connects —
            # see stream_list_devices for why.
            cmd = ["sudo", "-n", "ssh", "-o", "StrictHostKeyChecking=accept-new", *_SSH_OPTS,
                   node, "wipefs", "-a", device]
            yield sse("info", f"$ {' '.join(cmd)}")
            # wipefs itself finishes in well under a second; the timeout guards
            # against ssh not closing stdout because something the remote
            # command triggered (e.g. a udev worker reacting to the device
            # change) inherited the fd and is still running.
            rc = yield from stream_process(cmd, timeout=60, dry_run=dry_run, op=op)
            if rc == 0:
                yield sse_final_status(dry_run, f"[OK] {device} on {node} wiped — ready for NSD use.")
                if op:
                    _release_operation(op, "success")
            else:
                yield sse("error", f"[ERROR] wipefs failed on {node}:{device} (exit {rc}).")
                if op:
                    _release_operation(op, "error")
        except Exception as exc:
            yield sse("error", f"[ERROR] {exc}")
            if op:
                _release_operation(op, "error")
        finally:
            if op is not None and op["status"] == "running":
                _release_operation(op, "error")
            yield sse("done", "")

    return sse_response(generate())


# ---------------------------------------------------------------------------
# Post-configuration endpoints
# ---------------------------------------------------------------------------


# Ordinary users can create files under these. A deny-list, not a temp-file location.
_USER_WRITABLE_ROOTS = ("/tmp", "/var/tmp", "/dev/shm", "/home")  # nosec B108


def _unsafe_path_entry(binpath):
    """The first entry of `binpath` that must not go into sudo's secure_path,
    or None. A relative, empty or user-writable entry would let a local user
    plant a program that `sudo` then runs as root."""
    for entry in binpath.split(":"):
        if not entry.startswith("/") or ".." in entry.split("/"):
            return entry
        path = "/" + os.path.normpath(entry).lstrip("/")    # normpath keeps a leading "//"
        if any(path == root or path.startswith(root + "/") for root in _USER_WRITABLE_ROOTS):
            return entry
    return None


@app.route("/api/stream/postconfig/profiled", methods=["POST", "OPTIONS"])
def stream_profiled():
    """
    Creates /etc/profile.d/gpfs.sh and /etc/sudoers.d/gpfs-path on each
    given cluster node over SSH.  The profile snippet makes GPFS commands
    available to login shells; the sudoers snippet extends sudo's separate
    secure_path so `sudo mmhealth` works too.  The sudoers content is
    written to a temporary file, validated with visudo, and only then moved
    into place.
    """
    if request.method == "OPTIONS":
        return "", 204
    body    = request.get_json(silent=True) or {}
    binpath = body.get("binpath", "/usr/lpp/mmfs/bin").strip()
    nodes   = body.get("nodes", [])
    dry_run = bool(body.get("dry_run", False))
    source  = request.headers.get("X-Scale-Client", "web")

    def generate():
        op = None
        try:
            if not _SAFE_PATH_RE.fullmatch(binpath):
                yield sse("error", "[ERROR] Invalid binpath — only alphanumeric characters, '/', '.', '_', '-', and ':' are allowed.")
                return
            unsafe = _unsafe_path_entry(binpath)
            if unsafe is not None:
                yield sse("error", f"[ERROR] Invalid binpath entry {unsafe!r}: it goes into sudo's secure_path, so it "
                                   "must be an absolute directory that ordinary users cannot write to.")
                return
            if not nodes:
                yield sse("error", "[ERROR] At least one node is required.")
                return
            for n in nodes:
                if not _VALID_HOSTNAME_RE.fullmatch(n):
                    yield sse("error", f"[ERROR] Invalid node hostname: {n!r}")
                    return
            if not dry_run:
                op, busy = _claim_operation("postconfig-profiled", source)
                if busy:
                    yield sse("busy", f"[BUSY] Another operation is already running: {busy['name']} "
                                       f"(started via {busy['source']} at {_iso(busy['started_at'])}). "
                                       "Wait for it to finish or call check_operation.")
                    return

            dest = "/etc/profile.d/gpfs.sh"
            sudoers_dest = "/etc/sudoers.d/gpfs-path"
            sudoers_tmp = f"{sudoers_dest}.tmp"
            secure_path = f"/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:{binpath}"
            # binpath is already restricted to _SAFE_PATH_RE (alnum, / . _ - :),
            # so no shell-metacharacter risk in embedding it directly here.
            remote_cmd = (
                f"printf 'export PATH=$PATH:{binpath}\\n' > {dest} && chmod 644 {dest} && "
                f"printf 'Defaults secure_path=\"{secure_path}\"\\n' > {sudoers_tmp} && "
                f"chmod 440 {sudoers_tmp} && visudo -cf {sudoers_tmp} && "
                f"mv -f {sudoers_tmp} {sudoers_dest}"
            )
            failed = []
            for node in nodes:
                cmd = ["sudo", "-n", "ssh", "-o", "StrictHostKeyChecking=accept-new",
                       *_SSH_OPTS, node, remote_cmd]
                yield sse("info", f"$ sudo ssh {node} \"{remote_cmd}\"")
                rc = yield from stream_process(cmd, dry_run=dry_run, op=op)
                if rc != 0:
                    failed.append(node)

            if not failed:
                yield sse_final_status(
                    dry_run,
                    f"[OK] {dest} and {sudoers_dest} created on {len(nodes)} node(s). "
                    "Users must re-login (or source the profile) to apply the interactive PATH.",
                )
                if op:
                    _release_operation(op, "success")
            else:
                yield sse("error", f"[ERROR] Failed on: {', '.join(failed)}.")
                if op:
                    _release_operation(op, "error")
        except Exception as exc:
            yield sse("error", f"[ERROR] {exc}")
            if op:
                _release_operation(op, "error")
        finally:
            if op is not None and op["status"] == "running":
                _release_operation(op, "error")
            yield sse("done", "")

    return sse_response(generate())


@app.route("/api/stream/postconfig/guiuser", methods=["POST", "OPTIONS"])
def stream_guiuser():
    if request.method == "OPTIONS":
        return "", 204
    body     = request.get_json(silent=True) or {}
    username = body.get("username", "").strip()
    role     = body.get("role", "SecurityAdmin").strip()
    password = body.get("password", "").strip()
    # Default False — the web UI's existing call never sends this param.
    dry_run  = bool(body.get("dry_run", False))
    source   = request.headers.get("X-Scale-Client", "web")

    def generate():
        op = None
        try:
            if not username or not password:
                yield sse("error", "[ERROR] Username and password are required.")
                return
            if not _VALID_GUI_USERNAME_RE.fullmatch(username):
                yield sse("error", f"[ERROR] Invalid username: {username!r}")
                return
            if role not in _ALLOWED_GUI_ROLES:
                yield sse("error", f"[ERROR] Invalid role '{role}'. Must be one of: {', '.join(sorted(_ALLOWED_GUI_ROLES))}.")
                return
            if not dry_run:
                op, busy = _claim_operation("postconfig-guiuser", source)
                if busy:
                    yield sse("busy", f"[BUSY] Another operation is already running: {busy['name']} "
                                       f"(started via {busy['source']} at {_iso(busy['started_at'])}). "
                                       "Wait for it to finish or call check_operation.")
                    return
            gui_cli = "/usr/lpp/mmfs/gui/cli/mkuser"
            cmd = ["sudo", "-n", gui_cli, username, "-g", role, "-p", password]
            yield sse("info", f"$ sudo {gui_cli} {username} -g {role} -p ********")
            rc = yield from stream_process(cmd, dry_run=dry_run, op=op)
            if rc == 0:
                yield sse_final_status(dry_run, f"[OK] GUI user '{username}' created with role {role}.")
                if op:
                    _release_operation(op, "success")
            else:
                yield sse("error", f"[ERROR] mkuser exited with code {rc}.")
                if op:
                    _release_operation(op, "error")
        except Exception as exc:
            yield sse("error", f"[ERROR] {exc}")
            if op:
                _release_operation(op, "error")
        finally:
            if op is not None and op["status"] == "running":
                _release_operation(op, "error")
            yield sse("done", "")

    return sse_response(generate())


@app.route("/api/stream/postconfig/mmchconfig")
def stream_mmchconfig():
    allowed = {"maxFilesToCache", "maxStatCache", "pagepool", "maxMBpS", "autoBuildGPL"}
    settings = {k: v.strip() for k, v in request.args.items() if k in allowed and v.strip()}
    # Default False — the web UI's existing call never sends this param.
    dry_run = request.args.get("dry_run", "false").lower() in ("true", "1", "yes")
    source  = request.headers.get("X-Scale-Client", "web")

    def generate():
        op = None
        try:
            if not settings:
                yield sse("error", "[ERROR] No settings provided.")
                return
            for key, val in settings.items():
                if not _VALID_MMCHCONFIG_VALUE_RE.fullmatch(val):
                    yield sse("error", f"[ERROR] Invalid value for {key}: {val!r}")
                    return
            if not dry_run:
                op, busy = _claim_operation("postconfig-mmchconfig", source)
                if busy:
                    yield sse("busy", f"[BUSY] Another operation is already running: {busy['name']} "
                                       f"(started via {busy['source']} at {_iso(busy['started_at'])}). "
                                       "Wait for it to finish or call check_operation.")
                    return
            for key, val in settings.items():
                # These settings are persisted now and activated during a
                # controlled GPFS daemon restart.  Do not append -i:
                # maxFilesToCache/maxStatCache/maxMBpS are not generally
                # immediate tunables, pagepool has NSD, RAID, RDMA, and
                # dynamic-pagepool restrictions, and autoBuildGPL only takes
                # effect on the next kernel-triggered GPL module rebuild.
                cmd = ["sudo", "-n"] + mmcmd("mmchconfig", f"{key}={val}")
                yield sse("info", f"$ {' '.join(cmd)}")
                rc = yield from stream_process(cmd, dry_run=dry_run, op=op)
                if rc != 0:
                    yield sse("error", f"[ERROR] mmchconfig {key} exited with code {rc}.")
                    if op:
                        _release_operation(op, "error")
                    return
            yield sse_final_status(
                dry_run,
                "[OK] GPFS configuration settings saved. Unmount affected GPFS filesystems "
                "and restart the GPFS daemon on the affected nodes to activate them.",
            )
            if op:
                _release_operation(op, "success")
        except Exception as exc:
            yield sse("error", f"[ERROR] {exc}")
            if op:
                _release_operation(op, "error")
        finally:
            if op is not None and op["status"] == "running":
                _release_operation(op, "error")
            yield sse("done", "")

    return sse_response(generate())


@app.route("/api/stream/postupgrade/release-latest", methods=["POST", "OPTIONS"])
def stream_release_latest():
    """
    `mmchconfig release=LATEST -i` — activates the highest cluster
    functionality level supported by every currently-installed node's
    packages. Deliberately its own endpoint, not folded into the
    tunables-only `/api/stream/postconfig/mmchconfig` (allowlisted to
    maxFilesToCache/maxStatCache/pagepool/maxMBpS): bumping the cluster's
    effective release level is a much more consequential, semi-irreversible,
    cluster-wide action than a runtime performance tunable, and packages on
    every node must already be upgraded first — `upgrade run` only upgrades
    packages, it deliberately never does this itself.
    """
    if request.method == "OPTIONS":
        return "", 204
    body    = request.get_json(silent=True) or {}
    dry_run = bool(body.get("dry_run", True))
    source  = request.headers.get("X-Scale-Client", "web")

    def generate():
        op = None
        try:
            if not dry_run:
                op, busy = _claim_operation("release-latest", source)
                if busy:
                    yield sse("busy", f"[BUSY] Another operation is already running: {busy['name']} "
                                       f"(started via {busy['source']} at {_iso(busy['started_at'])}). "
                                       "Wait for it to finish or call check_operation.")
                    return
            cmd = ["sudo", "-n"] + mmcmd("mmchconfig", "release=LATEST", "-i")
            yield sse("info", f"$ {' '.join(cmd)}")
            rc = yield from stream_process(cmd, dry_run=dry_run, op=op)
            if rc == 0:
                yield sse_final_status(dry_run, "[OK] Cluster release level set to LATEST.")
                if op:
                    _release_operation(op, "success")
            else:
                yield sse("error", f"[ERROR] mmchconfig release=LATEST exited with code {rc}.")
                if op:
                    _release_operation(op, "error")
        except Exception as exc:
            yield sse("error", f"[ERROR] {exc}")
            if op:
                _release_operation(op, "error")
        finally:
            if op is not None and op["status"] == "running":
                _release_operation(op, "error")
            yield sse("done", "")

    return sse_response(generate())


_VALID_FS_VERSION_RE = re.compile(r'^(full|compat)$')

@app.route("/api/stream/postupgrade/filesystem-version", methods=["POST", "OPTIONS"])
def stream_filesystem_version():
    """
    `mmchfs <device> -V full|compat` — activates the on-disk filesystem
    format matching the cluster's current release level (full) or the
    latest format still compatible with older, not-yet-upgraded nodes
    (compat). Only these two literal values are accepted, matching the
    pattern `_ALLOWED_GPFS_FLAGS` already uses elsewhere in this file for
    mm-command arguments — never an arbitrary version string.
    """
    if request.method == "OPTIONS":
        return "", 204
    body    = request.get_json(silent=True) or {}
    device  = body.get("device", "").strip()
    version = body.get("version", "full").strip()
    dry_run = bool(body.get("dry_run", True))
    source  = request.headers.get("X-Scale-Client", "web")

    def generate():
        op = None
        try:
            if not device or not _VALID_GPFS_NAME_RE.fullmatch(device):
                yield sse("error", f"[ERROR] Invalid filesystem device name: {device!r}")
                return
            if not _VALID_FS_VERSION_RE.fullmatch(version):
                yield sse("error", f"[ERROR] Invalid version {version!r}. Must be 'full' or 'compat'.")
                return
            if not dry_run:
                op, busy = _claim_operation("filesystem-version", source)
                if busy:
                    yield sse("busy", f"[BUSY] Another operation is already running: {busy['name']} "
                                       f"(started via {busy['source']} at {_iso(busy['started_at'])}). "
                                       "Wait for it to finish or call check_operation.")
                    return
            cmd = ["sudo", "-n"] + mmcmd("mmchfs", device, "-V", version)
            yield sse("info", f"$ {' '.join(cmd)}")
            rc = yield from stream_process(cmd, dry_run=dry_run, op=op)
            if rc == 0:
                yield sse_final_status(dry_run, f"[OK] Filesystem {device} version set to {version}.")
                if op:
                    _release_operation(op, "success")
            else:
                yield sse("error", f"[ERROR] mmchfs -V {version} exited with code {rc}.")
                if op:
                    _release_operation(op, "error")
        except Exception as exc:
            yield sse("error", f"[ERROR] {exc}")
            if op:
                _release_operation(op, "error")
        finally:
            if op is not None and op["status"] == "running":
                _release_operation(op, "error")
            yield sse("done", "")

    return sse_response(generate())


# ---------------------------------------------------------------------------
# Protocol (CES) configuration: shared root filesystem/mountpoint/interface/
# export IP pool, and enabling NFS/SMB/S3/HDFS. Found as a real gap live: a
# successful `spectrumscale deploy` only installs and activates CES
# infrastructure (packages, the CES daemon, GUI, perfmon) — it never runs
# `config protocols` or `enable <protocol>` itself, so NFS/SMB/S3 stay
# "Disabled" in `node list` even after a clean install+deploy unless these
# are run explicitly. Confirmed against this toolkit version's own -h output
# rather than guessed.
# ---------------------------------------------------------------------------

_VALID_MOUNTPOINT_RE = re.compile(r'^/[A-Za-z0-9._/-]{1,254}$')
_VALID_INTERFACE_RE  = re.compile(r'^[A-Za-z0-9_.:-]{1,64}$')
_VALID_IPV4_RE = re.compile(
    r'^(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)$'
)
_VALID_PROTOCOLS = {"s3", "smb", "nfs", "hdfs"}


@app.route("/api/stream/protocols/config", methods=["POST", "OPTIONS"])
def stream_protocols_config():
    """
    `spectrumscale config protocols -f <fs> -m <mountpoint> [-i <interface>]
    [-e <export_ip_pool>]` — sets the CES shared-root filesystem/mountpoint
    and (optionally) the network interface and additional CES export IPs.
    Required before `enable <protocol>` will actually bring NFS/SMB/S3 up.
    """
    if request.method == "OPTIONS":
        return "", 204
    body           = request.get_json(silent=True) or {}
    toolkit, _tk_err = resolve_path(body.get("toolkit", "").strip())
    filesystem     = body.get("filesystem", "").strip()
    mountpoint     = body.get("mountpoint", "").strip()
    interface      = body.get("interface", "").strip()
    export_ip_pool = body.get("export_ip_pool", "").strip()
    dry_run        = bool(body.get("dry_run", True))
    source         = request.headers.get("X-Scale-Client", "web")

    def generate():
        op = None
        try:
            if _tk_err or not _sudo_isfile(toolkit):
                yield sse("error", f"[ERROR] Toolkit not usable: {_tk_err or _diagnose_path(toolkit)}")
                return
            if not filesystem or not _VALID_GPFS_NAME_RE.fullmatch(filesystem):
                yield sse("error", f"[ERROR] Invalid filesystem name: {filesystem!r}")
                return
            if not mountpoint or not _VALID_MOUNTPOINT_RE.fullmatch(mountpoint):
                yield sse("error", f"[ERROR] Invalid mountpoint: {mountpoint!r}")
                return
            if interface and not _VALID_INTERFACE_RE.fullmatch(interface):
                yield sse("error", f"[ERROR] Invalid interface: {interface!r}")
                return
            export_ips = [ip.strip() for ip in export_ip_pool.split(",") if ip.strip()]
            for ip in export_ips:
                if not _VALID_IPV4_RE.fullmatch(ip):
                    yield sse("error", f"[ERROR] Invalid export IP: {ip!r}")
                    return
            if not dry_run:
                op, busy = _claim_operation("protocols-config", source)
                if busy:
                    yield sse("busy", f"[BUSY] Another operation is already running: {busy['name']} "
                                       f"(started via {busy['source']} at {_iso(busy['started_at'])}). "
                                       "Wait for it to finish or call check_operation.")
                    return
            cmd = ["sudo", "-n", toolkit, "config", "protocols", "-f", filesystem, "-m", mountpoint]
            if interface:
                cmd += ["-i", interface]
            if export_ips:
                cmd += ["-e", ",".join(export_ips)]
            yield sse("info", f"$ {' '.join(cmd)}")
            rc = yield from stream_process(cmd, dry_run=dry_run, op=op)
            if rc == 0:
                yield sse_final_status(dry_run, "[OK] Protocol configuration set.")
                if op:
                    _release_operation(op, "success")
            else:
                yield sse("error", f"[ERROR] config protocols exited with code {rc}.")
                if op:
                    _release_operation(op, "error")
        except Exception as exc:
            yield sse("error", f"[ERROR] {exc}")
            if op:
                _release_operation(op, "error")
        finally:
            if op is not None and op["status"] == "running":
                _release_operation(op, "error")
            yield sse("done", "")

    return sse_response(generate())


@app.route("/api/stream/protocols/enable", methods=["POST", "OPTIONS"])
def stream_protocols_enable():
    """
    `spectrumscale enable <protocol> [<protocol> ...]` — actually turns on
    one or more of s3/smb/nfs/hdfs. Requires `config protocols` (shared
    root filesystem/mountpoint) to already be set.
    """
    if request.method == "OPTIONS":
        return "", 204
    body      = request.get_json(silent=True) or {}
    toolkit, _tk_err = resolve_path(body.get("toolkit", "").strip())
    protocols = body.get("protocols", [])
    dry_run   = bool(body.get("dry_run", True))
    source    = request.headers.get("X-Scale-Client", "web")

    def generate():
        op = None
        try:
            if _tk_err or not _sudo_isfile(toolkit):
                yield sse("error", f"[ERROR] Toolkit not usable: {_tk_err or _diagnose_path(toolkit)}")
                return
            if not protocols:
                yield sse("error", "[ERROR] At least one protocol is required.")
                return
            for proto in protocols:
                if proto not in _VALID_PROTOCOLS:
                    yield sse("error", f"[ERROR] Invalid protocol: {proto!r}. "
                                        f"Must be one of: {', '.join(sorted(_VALID_PROTOCOLS))}.")
                    return
            if not dry_run:
                op, busy = _claim_operation("protocols-enable", source)
                if busy:
                    yield sse("busy", f"[BUSY] Another operation is already running: {busy['name']} "
                                       f"(started via {busy['source']} at {_iso(busy['started_at'])}). "
                                       "Wait for it to finish or call check_operation.")
                    return
            cmd = ["sudo", "-n", toolkit, "enable"] + list(protocols)
            yield sse("info", f"$ {' '.join(cmd)}")
            rc = yield from stream_process(cmd, dry_run=dry_run, op=op)
            if rc == 0:
                yield sse_final_status(dry_run, f"[OK] Enabled: {', '.join(protocols)}.")
                if op:
                    _release_operation(op, "success")
            else:
                yield sse("error", f"[ERROR] enable exited with code {rc}.")
                if op:
                    _release_operation(op, "error")
        except Exception as exc:
            yield sse("error", f"[ERROR] {exc}")
            if op:
                _release_operation(op, "error")
        finally:
            if op is not None and op["status"] == "running":
                _release_operation(op, "error")
            yield sse("done", "")

    return sse_response(generate())


@app.route("/api/stream/postconfig/healthinterval")
def stream_healthinterval():
    interval = request.args.get("interval", "DEFAULT").strip().upper()
    nodes    = request.args.get("nodes", "all").strip()
    valid    = {"OFF", "LOW", "MEDIUM", "DEFAULT", "HIGH"}
    # Default False — the web UI's existing call never sends this param.
    dry_run  = request.args.get("dry_run", "false").lower() in ("true", "1", "yes")
    source   = request.headers.get("X-Scale-Client", "web")

    def generate():
        op = None
        try:
            if interval not in valid:
                yield sse("error", f"[ERROR] Invalid interval '{interval}'. Must be one of: {', '.join(sorted(valid))}.")
                return
            # `mmhealth config interval` is a cluster-wide setting.  Unlike
            # many other mm* commands it explicitly rejects remote execution
            # selectors (`-a`/`-N`), including `-N all`.
            if nodes != "all":
                yield sse("error", "[ERROR] Health monitoring interval is cluster-wide; nodes must be 'all'.")
                return
            if not dry_run:
                op, busy = _claim_operation("postconfig-healthinterval", source)
                if busy:
                    yield sse("busy", f"[BUSY] Another operation is already running: {busy['name']} "
                                       f"(started via {busy['source']} at {_iso(busy['started_at'])}). "
                                       "Wait for it to finish or call check_operation.")
                    return
            cmd = ["sudo", "-n"] + mmcmd("mmhealth", "config", "interval", interval)
            yield sse("info", f"$ {' '.join(cmd)}")
            rc = yield from stream_process(cmd, dry_run=dry_run, op=op)
            if rc == 0:
                yield sse_final_status(dry_run, f"[OK] Cluster health monitoring interval set to {interval}.")
                if op:
                    _release_operation(op, "success")
            else:
                yield sse("error", f"[ERROR] mmhealth config exited with code {rc}.")
                if op:
                    _release_operation(op, "error")
        except Exception as exc:
            yield sse("error", f"[ERROR] {exc}")
            if op:
                _release_operation(op, "error")
        finally:
            if op is not None and op["status"] == "running":
                _release_operation(op, "error")
            yield sse("done", "")

    return sse_response(generate())


@app.route("/api/stream/postconfig/afmgateway", methods=["POST", "OPTIONS"])
def stream_afmgateway():
    if request.method == "OPTIONS":
        return "", 204
    body    = request.get_json(silent=True) or {}
    proto   = body.get("proto", "nfs").strip()
    fs      = body.get("fs", "").strip()
    fileset = body.get("fileset", "").strip()
    node    = body.get("node", "").strip()
    mode    = body.get("mode", "ro").strip()
    # Default False — the web UI's existing call never sends this param.
    dry_run = bool(body.get("dry_run", False))
    source  = request.headers.get("X-Scale-Client", "web")

    def generate():
        op = None
        try:
            if not fs or not fileset or not node:
                yield sse("error", "[ERROR] Filesystem, fileset, and gateway node are required.")
                return
            if not _VALID_GPFS_NAME_RE.fullmatch(fs):
                yield sse("error", f"[ERROR] Invalid filesystem name: {fs!r}")
                return
            if not _VALID_GPFS_NAME_RE.fullmatch(fileset):
                yield sse("error", f"[ERROR] Invalid fileset name: {fileset!r}")
                return
            if not _VALID_HOSTNAME_RE.fullmatch(node):
                yield sse("error", f"[ERROR] Invalid gateway node: {node!r}")
                return
            if mode not in _ALLOWED_AFM_MODES:
                yield sse("error", f"[ERROR] Invalid AFM mode '{mode}'. Must be one of: {', '.join(sorted(_ALLOWED_AFM_MODES))}.")
                return
            if proto == "nfs":
                if not body.get("nfs_target", "").strip():
                    yield sse("error", "[ERROR] NFS target is required.")
                    return
            else:
                if not all(body.get(k, "").strip() for k in ("s3_url", "s3_bucket", "s3_key", "s3_secret")):
                    yield sse("error", "[ERROR] All S3 fields are required.")
                    return
            if not dry_run:
                op, busy = _claim_operation("postconfig-afmgateway", source)
                if busy:
                    yield sse("busy", f"[BUSY] Another operation is already running: {busy['name']} "
                                       f"(started via {busy['source']} at {_iso(busy['started_at'])}). "
                                       "Wait for it to finish or call check_operation.")
                    return

            # Step 1: create the fileset
            cmd1 = ["sudo", "-n"] + mmcmd("mmcrfileset", fs, fileset, "--inode-space", "new")
            yield sse("info", f"$ {' '.join(cmd1)}")
            rc = yield from stream_process(cmd1, dry_run=dry_run, op=op)
            if rc != 0:
                yield sse("error", f"[ERROR] mmcrfileset exited with code {rc}.")
                if op:
                    _release_operation(op, "error")
                return

            # Step 2: configure AFM target
            if proto == "nfs":
                nfs_target = body.get("nfs_target", "").strip()
                cmd2 = ["sudo", "-n"] + mmcmd("mmafmconfig", fs, fileset, "-N", node,
                        "--afm-target", f"nfs://{nfs_target}", "--afm-mode", mode)
                yield sse("info", f"$ {' '.join(cmd2)}")
            else:
                s3_url    = body.get("s3_url", "").strip()
                s3_bucket = body.get("s3_bucket", "").strip()
                s3_key    = body.get("s3_key", "").strip()
                s3_secret = body.get("s3_secret", "").strip()
                cmd2 = ["sudo", "-n"] + mmcmd("mmafmconfig", fs, fileset, "-N", node,
                        "--afm-target", f"s3://{s3_url}/{s3_bucket}",
                        "--afm-mode", mode, "-K", s3_key, "-E", s3_secret)
                yield sse("info", f"$ sudo {MMFS_BIN}/mmafmconfig {fs} {fileset} -N {node} --afm-target s3://{s3_url}/{s3_bucket} --afm-mode {mode} -K {s3_key} -E ********")

            rc = yield from stream_process(cmd2, dry_run=dry_run, op=op)
            if rc != 0:
                yield sse("error", f"[ERROR] mmafmconfig exited with code {rc}.")
                if op:
                    _release_operation(op, "error")
                return

            # Step 3: link the fileset
            junction = f"/ibm/{fs}/{fileset}"
            cmd3 = ["sudo", "-n"] + mmcmd("mmlinkfileset", fs, fileset, "-J", junction)
            yield sse("info", f"$ {' '.join(cmd3)}")
            rc = yield from stream_process(cmd3, dry_run=dry_run, op=op)
            if rc == 0:
                yield sse_final_status(dry_run, f"[OK] AFM fileset '{fileset}' configured and linked at {junction}.")
                if op:
                    _release_operation(op, "success")
            else:
                yield sse("error", f"[ERROR] mmlinkfileset exited with code {rc}.")
                if op:
                    _release_operation(op, "error")
        except Exception as exc:
            yield sse("error", f"[ERROR] {exc}")
            if op:
                _release_operation(op, "error")
        finally:
            if op is not None and op["status"] == "running":
                _release_operation(op, "error")
            yield sse("done", "")

    return sse_response(generate())


# ---------------------------------------------------------------------------
# Install / deploy / precheck phases
# ---------------------------------------------------------------------------

PHASE_CMDS = {
    "precheck-install":  ["install", "--precheck"],
    "install":           ["install"],
    "postcheck-install": ["install", "--postcheck"],
    "enable-daemon":     ["scaleadmd", "enable"],
    "nodeid-define":     ["nodeid", "define"],
    "precheck-deploy":   ["deploy", "--precheck"],
    "deploy":            ["deploy"],
    "postcheck-deploy":  ["deploy", "--postcheck"],
    # `spectrumscale upgrade` takes a positional subcommand, not flags —
    # confirmed against `spectrumscale upgrade -h`:
    #   {config,run,precheck,postcheck,showversions}
    # There is no --upgrade-protocols flag; `run` already upgrades GPFS,
    # S3, NFS, SMB, HDFS, and Performance Monitoring together.
    "upgrade-precheck":     ["upgrade", "precheck"],
    "upgrade-run":          ["upgrade", "run"],
    "upgrade-postcheck":    ["upgrade", "postcheck"],
    "upgrade-showversions": ["upgrade", "showversions"],
}

# Every install, deploy and upgrade check/run; showversions only reports packages.
_SKIP_SSH_PHASES = {p for p in PHASE_CMDS if "install" in p or "deploy" in p} | {
    "upgrade-precheck", "upgrade-run", "upgrade-postcheck",
}

@app.route("/api/stream/phase")
def stream_phase():
    toolkit,  _tk_err  = resolve_path(request.args.get("toolkit", "").strip())
    phase    = request.args.get("phase", "").strip()
    # On by default for the phases that support it; callers opt out explicitly.
    skip_ssh = request.args.get("skip_ssh", "true").lower() not in ("false", "0", "no")
    dry_run  = request.args.get("dry_run", "false").lower() in ("true", "1", "yes")
    # Some phases prompt for interactive confirmation — e.g. `upgrade run`
    # asks "Do you want to continue the parallel offline upgrade process?
    # [y/N]" when every node is designated offline. stream_process's stdin
    # is /dev/null by default, so without an explicit answer the prompt
    # hits EOF and the toolkit fails with "An unexpected error occurred"
    # instead of hanging — confirmed live. confirm=true answers "y".
    confirm  = request.args.get("confirm", "false").lower() in ("true", "1", "yes")
    source   = request.headers.get("X-Scale-Client", "web")

    def generate():
        op = None
        try:
            if _tk_err or not _sudo_isfile(toolkit):
                yield sse("error", f"[ERROR] Toolkit not usable: {_tk_err or _diagnose_path(toolkit)}")
                return
            args = PHASE_CMDS.get(phase)
            if args is None:
                yield sse("error", f"[ERROR] Unknown phase: {phase}")
                return

            if not dry_run:
                op, busy = _claim_operation(f"phase:{phase}", source)
                if busy:
                    yield sse("busy", f"[BUSY] Another operation is already running: {busy['name']} "
                                       f"(started via {busy['source']} at {_iso(busy['started_at'])}). "
                                       "Wait for it to finish or call check_operation.")
                    return

            cmd = ["sudo", "-n", toolkit] + args
            if skip_ssh and phase in _SKIP_SSH_PHASES:
                cmd += ["--skip", "ssh"]
            yield sse("info", f"$ {' '.join(cmd)}")
            stdin_text = "y\n" if confirm else None
            rc = yield from stream_process(cmd, dry_run=dry_run, op=op, stdin_text=stdin_text)
            if rc == 0:
                yield sse_final_status(dry_run, f"[OK] {phase} completed successfully.")
                if op:
                    _release_operation(op, "success")
            else:
                yield sse("error", f"[ERROR] {phase} exited with code {rc}.")
                if op:
                    _release_operation(op, "error")
        except Exception as exc:
            yield sse("error", f"[ERROR] {exc}")
            if op:
                _release_operation(op, "error")
        finally:
            if op is not None and op["status"] == "running":
                _release_operation(op, "error")
            yield sse("done", "")

    return sse_response(generate())


@app.route("/api/stream/upgrade/offline-nodes", methods=["POST", "OPTIONS"])
def stream_upgrade_offline_nodes():
    """
    `spectrumscale upgrade config offline -N <node1,node2,...>` — designates
    nodes for an offline upgrade: `upgrade run` will upgrade their packages
    without restarting GPFS on them, so `mmstartup` must be run manually on
    each afterward. This is a separate opt-in step from a normal `upgrade
    run`, which otherwise does an automatic rolling/online upgrade one node
    at a time. Confirmed against IBM's documented toolkit behavior — there
    is no corresponding "mark online again" subcommand documented, so this
    endpoint only supports designating nodes offline, not reverting it.
    """
    if request.method == "OPTIONS":
        return "", 204
    body    = request.get_json(silent=True) or {}
    toolkit, _tk_err = resolve_path(body.get("toolkit", "").strip())
    nodes   = [str(n).strip() for n in body.get("nodes", []) if str(n).strip()]
    dry_run = bool(body.get("dry_run", True))
    source  = request.headers.get("X-Scale-Client", "web")

    def generate():
        op = None
        try:
            if _tk_err or not _sudo_isfile(toolkit):
                yield sse("error", f"[ERROR] Toolkit not usable: {_tk_err or _diagnose_path(toolkit)}")
                return
            if not nodes:
                yield sse("error", "[ERROR] At least one node is required.")
                return
            for n in nodes:
                if not _VALID_HOSTNAME_RE.fullmatch(n):
                    yield sse("error", f"[ERROR] Invalid node hostname: {n!r}")
                    return
            if not dry_run:
                op, busy = _claim_operation("upgrade-offline-nodes", source)
                if busy:
                    yield sse("busy", f"[BUSY] Another operation is already running: {busy['name']} "
                                       f"(started via {busy['source']} at {_iso(busy['started_at'])}). "
                                       "Wait for it to finish or call check_operation.")
                    return
            cmd = ["sudo", "-n", toolkit, "upgrade", "config", "offline", "-N", ",".join(nodes)]
            yield sse("info", f"$ {' '.join(cmd)}")
            rc = yield from stream_process(cmd, dry_run=dry_run, op=op)
            if rc == 0:
                yield sse_final_status(dry_run, f"[OK] {len(nodes)} node(s) designated for offline upgrade.")
                if op:
                    _release_operation(op, "success")
            else:
                yield sse("error", f"[ERROR] upgrade config offline exited with code {rc}.")
                if op:
                    _release_operation(op, "error")
        except Exception as exc:
            yield sse("error", f"[ERROR] {exc}")
            if op:
                _release_operation(op, "error")
        finally:
            if op is not None and op["status"] == "running":
                _release_operation(op, "error")
            yield sse("done", "")

    return sse_response(generate())


def _stream_mm_node_command(mm_binary, nodes, dry_run, op_name, source, success_verb,
                            subcommand=(), extra=()):
    """
    Shared body for mmshutdown/mmstartup/`mmces node ...`: all take
    `-N <comma-list>` (after any subcommand words), all are node-identity-sensitive in exactly the way this session's
    `/etc/hosts` investigation surfaced for other mm/spectrumscale
    commands, so both get the same hostname validation and comma-join
    as start_upgrade_offline_nodes rather than trusting a raw string.
    """
    if not nodes:
        yield sse("error", "[ERROR] At least one node is required.")
        return
    for n in nodes:
        if not _VALID_HOSTNAME_RE.fullmatch(n):
            yield sse("error", f"[ERROR] Invalid node hostname: {n!r}")
            return
    op = None
    if not dry_run:
        op, busy = _claim_operation(op_name, source)
        if busy:
            yield sse("busy", f"[BUSY] Another operation is already running: {busy['name']} "
                               f"(started via {busy['source']} at {_iso(busy['started_at'])}). "
                               "Wait for it to finish or call check_operation.")
            return
    try:
        cmd = ["sudo", "-n"] + mmcmd(mm_binary, *subcommand, "-N", ",".join(nodes), *extra)
        yield sse("info", f"$ {' '.join(cmd)}")
        rc = yield from stream_process(cmd, dry_run=dry_run, op=op)
        if rc == 0:
            yield sse_final_status(dry_run, f"[OK] {len(nodes)} node(s) {success_verb}.")
            if op:
                _release_operation(op, "success")
        else:
            yield sse("error", f"[ERROR] {mm_binary} exited with code {rc}.")
            if op:
                _release_operation(op, "error")
    except Exception as exc:
        yield sse("error", f"[ERROR] {exc}")
        if op:
            _release_operation(op, "error")
    finally:
        if op is not None and op["status"] == "running":
            _release_operation(op, "error")
        yield sse("done", "")


@app.route("/api/stream/gpfs/shutdown", methods=["POST", "OPTIONS"])
def stream_gpfs_shutdown():
    """
    `mmshutdown -N <node1,node2,...>` — stops the GPFS daemon on the given
    nodes. Required before `spectrumscale upgrade config offline -N
    <node>` will accept a node (confirmed live: it refuses with "cannot be
    designated for offline upgrade until the GPFS daemon running on the
    node is stopped" otherwise).
    """
    if request.method == "OPTIONS":
        return "", 204
    body    = request.get_json(silent=True) or {}
    nodes   = [str(n).strip() for n in body.get("nodes", []) if str(n).strip()]
    dry_run = bool(body.get("dry_run", True))
    source  = request.headers.get("X-Scale-Client", "web")
    return sse_response(_stream_mm_node_command("mmshutdown", nodes, dry_run, "gpfs-shutdown", source, "shut down"))


@app.route("/api/stream/gpfs/startup", methods=["POST", "OPTIONS"])
def stream_gpfs_startup():
    """
    `mmstartup -N <node1,node2,...>` — starts the GPFS daemon on the given
    nodes. The manual step an offline-upgraded node needs afterward, since
    `upgrade run` deliberately never restarts GPFS on nodes designated
    offline via `upgrade config offline`.
    """
    if request.method == "OPTIONS":
        return "", 204
    body    = request.get_json(silent=True) or {}
    nodes   = [str(n).strip() for n in body.get("nodes", []) if str(n).strip()]
    dry_run = bool(body.get("dry_run", True))
    source  = request.headers.get("X-Scale-Client", "web")
    return sse_response(_stream_mm_node_command("mmstartup", nodes, dry_run, "gpfs-startup", source, "started up"))


@app.route("/api/stream/ces/suspend", methods=["POST", "OPTIONS"])
def stream_ces_suspend():
    """
    `mmces node suspend -N <node1,node2,...> --stop` — suspends Cluster
    Export Services on protocol nodes and stops their protocol services. Required before `spectrumscale upgrade
    config offline -N <node>` will accept a protocol node (confirmed live:
    "cannot be designated for offline upgrade until the Cluster Export
    Service (CES) has been suspended on it"). Undo with ces/resume.
    """
    if request.method == "OPTIONS":
        return "", 204
    body    = request.get_json(silent=True) or {}
    nodes   = [str(n).strip() for n in body.get("nodes", []) if str(n).strip()]
    dry_run = bool(body.get("dry_run", True))
    source  = request.headers.get("X-Scale-Client", "web")
    return sse_response(_stream_mm_node_command(
        "mmces", nodes, dry_run, "ces-suspend", source, "suspended in CES",
        subcommand=("node", "suspend"), extra=("--stop",)))


@app.route("/api/stream/ces/resume", methods=["POST", "OPTIONS"])
def stream_ces_resume():
    """
    `mmces node resume -N <node1,node2,...> --start` — resumes suspended
    protocol nodes and starts their protocol services, normally after an offline upgrade
    and mmstartup.
    """
    if request.method == "OPTIONS":
        return "", 204
    body    = request.get_json(silent=True) or {}
    nodes   = [str(n).strip() for n in body.get("nodes", []) if str(n).strip()]
    dry_run = bool(body.get("dry_run", True))
    source  = request.headers.get("X-Scale-Client", "web")
    return sse_response(_stream_mm_node_command(
        "mmces", nodes, dry_run, "ces-resume", source, "resumed in CES",
        subcommand=("node", "resume"), extra=("--start",)))


# ---------------------------------------------------------------------------
# CCR status check
# ---------------------------------------------------------------------------

@app.route("/api/stream/ccr-status")
def stream_ccr_status():
    def generate():
        try:
            cmd = ["sudo", "-n"] + mmcmd("mmlscluster")
            yield sse("info", f"$ sudo {MMFS_BIN}/mmlscluster")
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0
            )
            found = False
            for raw in iter(proc.stdout.readline, b""):
                line = raw.decode("utf-8", errors="replace").rstrip()
                if "repository" in line.lower():
                    found = True
                    yield sse("success", line)
                else:
                    yield sse("normal", line)
            rc = proc.wait()
            if rc != 0:
                yield sse("error", f"[ERROR] mmlscluster exited with code {rc}.")
            elif not found:
                yield sse("warn", "[WARN] No 'Repository type' line found — CCR may not be enabled on this cluster.")
            else:
                yield sse("success", "[OK] CCR is configured.")
        except FileNotFoundError:
            yield sse("error", f"[ERROR] {MMFS_BIN}/mmlscluster not found — is IBM Storage Scale installed?")
        except Exception as exc:
            yield sse("error", f"[ERROR] {exc}")
        finally:
            yield sse("done", "")
    return sse_response(generate())


@app.route("/api/probe/cluster-nodes")
def probe_cluster_nodes():
    """Parse mmlscluster output and return the node list as JSON."""
    try:
        result = subprocess.run(
            ["sudo", "-n"] + mmcmd("mmlscluster"),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, timeout=15,
        )
        nodes = []
        in_node_section = False
        for line in result.stdout.splitlines():
            stripped = line.strip()
            # Header line signals start of node table
            if re.search(r'daemon node name', stripped, re.IGNORECASE):
                in_node_section = True
                continue
            if in_node_section:
                if not stripped or stripped.startswith('-'):
                    continue
                # Columns: number  daemon-name  ip  admin-name  [designation]
                parts = stripped.split()
                if len(parts) >= 2 and parts[0].isdigit():
                    nodes.append(parts[1])  # daemon node name
        if result.returncode != 0 and not nodes:
            return jsonify({"error": result.stdout.strip() or f"mmlscluster exited {result.returncode}"}), 500
        return jsonify({"nodes": nodes})
    except FileNotFoundError:
        return jsonify({"error": f"{MMFS_BIN}/mmlscluster not found — is IBM Storage Scale installed?"}), 500
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


# ---------------------------------------------------------------------------
# Ansible version check
# ---------------------------------------------------------------------------

@app.route("/api/stream/check-ansible")
def stream_check_ansible():
    def generate():
        try:
            result = subprocess.run(
                ["ansible", "--version"],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, timeout=10,
            )
            first_line = result.stdout.splitlines()[0] if result.stdout.strip() else ""
            yield sse("normal", first_line or "[WARN] No output from ansible --version")

            m = re.search(r"(\d+)\.(\d+)\.(\d+)", first_line)
            if not m:
                yield sse("warn", "[WARN] Could not parse ansible version — check manually.")
            else:
                major, minor = int(m.group(1)), int(m.group(2))
                version_str = m.group(0)
                if major > 2 or (major == 2 and minor >= 24):
                    yield sse("error",
                        f"[ERROR] ansible-core {version_str} is INCOMPATIBLE with the toolkit.")
                    yield sse("error",
                        "[ERROR] Downgrade: pip install 'ansible-core<2.24'")
                    yield sse("ansible-compat", "fail")
                else:
                    yield sse("success", f"[OK] ansible-core {version_str} is compatible (< 2.24).")
                    yield sse("ansible-compat", "ok")
        except FileNotFoundError:
            yield sse("warn", "[WARN] ansible not found — it may not be installed yet.")
            yield sse("ansible-compat", "missing")
        except Exception as exc:
            yield sse("error", f"[ERROR] {exc}")
        finally:
            yield sse("done", "")
    return sse_response(generate())


# ---------------------------------------------------------------------------
# Locale check
# ---------------------------------------------------------------------------

@app.route("/api/stream/check-locale")
def stream_check_locale():
    def generate():
        try:
            yield sse("info", "$ locale | grep LC_ALL")
            result = subprocess.run(
                ["locale"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, timeout=5,
            )
            for line in result.stdout.splitlines():
                if "LC_ALL" in line:
                    yield sse("normal", line)
                    val = line.split("=", 1)[-1].strip().strip('"')
                    if not val or val == "C" or val == "POSIX":
                        yield sse("warn",
                            "[WARN] LC_ALL is not set or is C/POSIX — set it before installing:")
                        yield sse("warn", "       export LC_ALL=en_US.UTF-8")
                    else:
                        yield sse("success", f"[OK] LC_ALL={val}")
                    break
            else:
                yield sse("warn", "[WARN] LC_ALL not found in locale output.")
        except Exception as exc:
            yield sse("error", f"[ERROR] {exc}")
        finally:
            yield sse("done", "")
    return sse_response(generate())


# ---------------------------------------------------------------------------
# NFS core dump enable / disable
# ---------------------------------------------------------------------------

@app.route("/api/stream/nfs-core-dump", methods=["POST", "OPTIONS"])
def stream_nfs_core_dump():
    if request.method == "OPTIONS":
        return "", 204
    body             = request.get_json(silent=True) or {}
    toolkit, _tk_err = resolve_path(body.get("toolkit", "").strip())
    mode             = body.get("mode", "enable").strip().lower()
    # Default False — the web UI's existing call never sends this param.
    dry_run          = bool(body.get("dry_run", False))
    source           = request.headers.get("X-Scale-Client", "web")

    def generate():
        op = None
        try:
            if mode not in ("enable", "disable"):
                yield sse("error", f"[ERROR] Invalid mode '{mode}'. Use 'enable' or 'disable'.")
                return
            if _tk_err or not _sudo_isfile(toolkit):
                yield sse("error", f"[ERROR] Toolkit not usable: {_tk_err or _diagnose_path(toolkit)}")
                return
            if not dry_run:
                op, busy = _claim_operation("nfs-core-dump", source)
                if busy:
                    yield sse("busy", f"[BUSY] Another operation is already running: {busy['name']} "
                                       f"(started via {busy['source']} at {_iso(busy['started_at'])}). "
                                       "Wait for it to finish or call check_operation.")
                    return
            cmd = ["sudo", "-n", toolkit, "nfs_core_dump", mode]
            yield sse("info", f"$ {' '.join(cmd)}")
            rc = yield from stream_process(cmd, dry_run=dry_run, op=op)
            if rc == 0:
                yield sse_final_status(dry_run, f"[OK] NFS core dump {mode}d.")
                if op:
                    _release_operation(op, "success")
            else:
                yield sse("error", f"[ERROR] nfs_core_dump {mode} exited with code {rc}.")
                if op:
                    _release_operation(op, "error")
        except Exception as exc:
            yield sse("error", f"[ERROR] {exc}")
            if op:
                _release_operation(op, "error")
        finally:
            if op is not None and op["status"] == "running":
                _release_operation(op, "error")
            yield sse("done", "")
    return sse_response(generate())


# ---------------------------------------------------------------------------

@app.route("/api/stream/node-identity", methods=["POST", "OPTIONS"])
def stream_node_identity():
    if request.method == "OPTIONS":
        return "", 204
    body         = request.get_json(silent=True) or {}
    tls_dir_raw  = body.get("tls_dir", "~/tls").strip()
    org_name     = body.get("org_name", "IBM").strip() or "IBM"
    cluster_name = body.get("cluster_name", "").strip()
    ca_cn        = body.get("ca_cn", "ScaleCA").strip() or "ScaleCA"
    days_raw     = body.get("days", 10000)
    nodes        = body.get("nodes", [])
    ssh_user     = body.get("ssh_user", "root").strip() or "root"
    # Validate early — before the generator runs
    _ni_errors = []
    try:
        days = max(1, min(int(days_raw), 36525))
    except (ValueError, TypeError):
        days = None
        _ni_errors.append(f"Invalid days: {days_raw!r} (must be a whole number)")
    if not _VALID_SUBJ_FIELD_RE.fullmatch(org_name):
        _ni_errors.append(f"Invalid org name: {org_name!r}")
    if not _VALID_SUBJ_FIELD_RE.fullmatch(ca_cn):
        _ni_errors.append(f"Invalid CA CN: {ca_cn!r}")
    if cluster_name and not _VALID_SUBJ_FIELD_RE.fullmatch(cluster_name):
        _ni_errors.append(f"Invalid cluster name: {cluster_name!r}")
    if not _VALID_SSH_USER_RE.fullmatch(ssh_user):
        _ni_errors.append(f"Invalid SSH user: {ssh_user!r}")
    import_ssh   = bool(body.get("import_via_ssh", False))
    add_trust    = bool(body.get("add_trust", False))

    def generate():
        try:
            if _ni_errors:
                for err in _ni_errors:
                    yield sse("error", f"[ERROR] {err}")
                return
            tls_dir = os.path.expanduser(tls_dir_raw)
            resolved = os.path.abspath(tls_dir)
            if not any(resolved.startswith(r) for r in _ALLOWED_ROOTS):
                yield sse("error", f"[ERROR] TLS directory not in an allowed path: {resolved}")
                return
            if not cluster_name:
                yield sse("error", "[ERROR] Cluster name is required for certificate CN.")
                return
            if not nodes:
                yield sse("error", "[ERROR] No nodes configured.")
                return

            # 1. Create TLS directory, owned by the service user so that the
            # unprivileged openssl / scp steps below can read and write it
            cmd = ["sudo", "-n", "mkdir", "-p", tls_dir]
            yield sse("info", f"$ {' '.join(cmd)}")
            rc = yield from stream_process(cmd)
            if rc != 0:
                yield sse("error", "[ERROR] Could not create TLS directory.")
                return
            cmd = ["sudo", "-n", "chown", "-R", f"{os.getuid()}:{os.getgid()}", tls_dir]
            yield sse("info", f"$ sudo chown -R $(id -u):$(id -g) {tls_dir}")
            rc = yield from stream_process(cmd)
            if rc != 0:
                yield sse("error", "[ERROR] Could not take ownership of TLS directory.")
                return

            ca_key = os.path.join(tls_dir, "ca.key")
            ca_crt = os.path.join(tls_dir, "ca.crt")

            # 2. Generate CA private key (skip if already exists)
            if not _sudo_test("-e", ca_key):
                cmd = ["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", ca_key]
                yield sse("info", f"$ {' '.join(cmd)}")
                rc = yield from stream_process(cmd)
                if rc != 0:
                    yield sse("error", "[ERROR] CA key generation failed.")
                    return
            else:
                yield sse("info", f"# CA key already exists: {ca_key} (reusing)")

            # 3. Generate self-signed CA certificate (skip if already exists)
            if not _sudo_test("-e", ca_crt):
                subj = f"/O={org_name}/CN={ca_cn}"
                cmd = ["openssl", "req", "-new", "-x509", "-sha256",
                       "-key", ca_key, "-out", ca_crt,
                       "-subj", subj, "-days", str(days)]
                yield sse("info", f"$ {' '.join(cmd)}")
                rc = yield from stream_process(cmd)
                if rc != 0:
                    yield sse("error", "[ERROR] CA cert generation failed.")
                    return
            else:
                yield sse("info", f"# CA cert already exists: {ca_crt} (reusing)")

            yield sse("success", "[OK] CA ready.")

            # 4. Per-node certificate generation
            for node_info in nodes:
                hostname = (node_info.get("hostname") or "").strip()
                fqdn     = (node_info.get("fqdn") or "").strip() or hostname
                if not hostname:
                    continue
                if not _VALID_HOSTNAME_RE.fullmatch(hostname):
                    yield sse("error", f"[ERROR] Invalid hostname: {hostname!r}")
                    continue
                if fqdn != hostname and not _VALID_HOSTNAME_RE.fullmatch(fqdn):
                    yield sse("error", f"[ERROR] Invalid FQDN: {fqdn!r}")
                    continue

                short_name = hostname.split(".")[0]
                node_key  = os.path.join(tls_dir, f"{hostname}.key")
                node_csr  = os.path.join(tls_dir, f"{hostname}.csr")
                node_pem  = os.path.join(tls_dir, f"{hostname}.pem")
                san_conf  = os.path.join(tls_dir, f"{hostname}-san.conf")

                yield sse("info", f"# ── Node: {hostname} ──")

                # Generate node private key
                cmd = ["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", node_key]
                yield sse("info", f"$ {' '.join(cmd)}")
                rc = yield from stream_process(cmd)
                if rc != 0:
                    yield sse("error", f"[ERROR] Key generation failed for {hostname}.")
                    continue

                # Generate CSR with cluster name as CN
                subj = f"/O={org_name}/CN={cluster_name}"
                cmd = ["openssl", "req", "-new", "-sha256",
                       "-key", node_key, "-out", node_csr, "-subj", subj]
                yield sse("info", f"$ {' '.join(cmd)}")
                rc = yield from stream_process(cmd)
                if rc != 0:
                    yield sse("error", f"[ERROR] CSR generation failed for {hostname}.")
                    continue

                # Write SAN config file
                san_content = (
                    "[req]\nreq_extensions = v3_req\n"
                    "[v3_req]\nsubjectAltName = @alt_names\n"
                    "[alt_names]\n"
                    f"DNS.1 = {short_name}\n"
                    f"DNS.2 = {fqdn}\n"
                )
                try:
                    with open(san_conf, "w") as f:
                        f.write(san_content)
                    yield sse("info", f"# SAN config written: {san_conf}")
                except OSError as exc:
                    yield sse("error", f"[ERROR] Could not write SAN config: {exc}")
                    continue

                # Sign node certificate with CA
                cmd = ["openssl", "x509", "-req",
                       "-in", node_csr, "-CA", ca_crt, "-CAkey", ca_key,
                       "-CAcreateserial", "-out", node_pem,
                       "-days", str(days), "-sha256",
                       "-extensions", "v3_req", "-extfile", san_conf]
                yield sse("info", f"$ {' '.join(cmd)}")
                rc = yield from stream_process(cmd)
                if rc != 0:
                    yield sse("error", f"[ERROR] Cert signing failed for {hostname}.")
                    continue

                # Verify certificate chain
                cmd = ["openssl", "verify", "-CAfile", ca_crt, node_pem]
                yield sse("info", f"$ {' '.join(cmd)}")
                rc = yield from stream_process(cmd)
                if rc != 0:
                    yield sse("error", f"[ERROR] Cert verification failed for {hostname}.")
                    continue

                yield sse("success", f"[OK] Certificate ready for {hostname}.")

                # Import via SSH (distribute + scalectl)
                if import_ssh:
                    for fname in [f"{hostname}.pem", f"{hostname}.key", "ca.crt"]:
                        src = os.path.join(tls_dir, fname)
                        dst = f"{ssh_user}@{hostname}:{tls_dir}/"
                        cmd = ["scp", src, dst]
                        yield sse("info", f"$ {' '.join(cmd)}")
                        rc = yield from stream_process(cmd)
                        if rc != 0:
                            yield sse("error", f"[ERROR] SCP failed for {fname} to {hostname}.")
                    q_dir  = shlex.quote(tls_dir)
                    q_pem  = shlex.quote(f"{tls_dir}/{hostname}.pem")
                    q_key  = shlex.quote(f"{tls_dir}/{hostname}.key")
                    q_ca   = shlex.quote(f"{tls_dir}/ca.crt")
                    remote_cmd = (
                        f"mkdir -p {q_dir} && "
                        f"scalectl node config set "
                        f"--cert {q_pem} "
                        f"--key {q_key} "
                        f"--chain {q_ca}"
                    )
                    cmd = ["ssh", "-o", "StrictHostKeyChecking=accept-new", *_SSH_OPTS,
                           f"{ssh_user}@{hostname}", remote_cmd]
                    yield sse("info", f"$ {' '.join(cmd)}")
                    # scalectl may reload/restart a local service as part of
                    # importing the identity — same "ssh won't close stdout
                    # until everything it spawned exits" risk as wipefs, with
                    # more headroom since a reload can legitimately take longer.
                    rc = yield from stream_process(cmd, timeout=90)
                    if rc != 0:
                        yield sse("error", f"[ERROR] scalectl import failed on {hostname}.")
                    else:
                        yield sse("success", f"[OK] Identity imported on {hostname}.")
                else:
                    yield sse("info", f"# Manual import for {hostname}:")
                    yield sse("info", f"#   scp {tls_dir}/{hostname}.pem {tls_dir}/{hostname}.key {tls_dir}/ca.crt {ssh_user}@{hostname}:{tls_dir}/")
                    yield sse("info", f"#   ssh {ssh_user}@{hostname} 'scalectl node config set --cert {tls_dir}/{hostname}.pem --key {tls_dir}/{hostname}.key --chain {tls_dir}/ca.crt'")

            # 5. Add CA cert to local system trust store
            if add_trust:
                trust_path = "/etc/pki/ca-trust/source/anchors/scale-ca.crt"
                cmd = ["sudo", "-n", "cp", ca_crt, trust_path]
                yield sse("info", f"$ {' '.join(cmd)}")
                rc = yield from stream_process(cmd)
                if rc == 0:
                    cmd = ["sudo", "-n", "update-ca-trust"]
                    yield sse("info", f"$ {' '.join(cmd)}")
                    yield from stream_process(cmd)
                    yield sse("success", "[OK] CA added to system trust store.")
                else:
                    yield sse("error", "[ERROR] Could not copy CA to trust store (check permissions).")

            yield sse("success", "[DONE] Node identity setup complete.")
        except Exception as exc:
            yield sse("error", f"[ERROR] {exc}")
        finally:
            yield sse("done", "")

    return sse_response(generate())


# ---------------------------------------------------------------------------

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5001"))
    print("IBM Storage Scale Toolkit — backend server")
    print(f"Listening on http://127.0.0.1:{port}  (loopback only)")
    print("Press Ctrl+C to stop.\n")
    try:
        from waitress import serve
        serve(app, host="127.0.0.1", port=port)
    except ImportError:
        print("waitress not installed — falling back to Flask's development server.")
        print("Install waitress for production-grade serving: pip install waitress\n")
        app.run(host="127.0.0.1", port=port, debug=False, threaded=True, use_reloader=False)
