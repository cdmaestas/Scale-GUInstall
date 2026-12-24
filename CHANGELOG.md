# Changelog

## [Unreleased]

- **Safety:** importing a configuration that was exported while live switched the page to live while the header, banner and Settings still said "Dry Run", so the next Run Install ran for real. An import now always turns Dry Run on, and exports no longer contain the mode.

- **Safety:** the Pre/Post Checks page showed fixed results (`[PASS] SSH: All nodes reachable (5/5)`, `All 8 NSDs active and healthy`) without contacting any node, even in live mode. It now runs the toolkit's own install, deploy and upgrade pre-checks and post-checks, and reports a pass only when the toolkit exits 0. The check lists it offered, which nothing implemented, are gone. **Treat any earlier result from that page as no check at all.**

- **Fixed:** Node Configuration ended in `[OK] All node add commands completed.`, and `check_operation` reported success, even when nodes failed to be added. It now ends in an error that names them, and says which ones are no longer in the cluster definition (each node is deleted before it is added again).

- **Fixed:** the page took "another operation is already running" as success: it recorded a setup that never ran, and added a disk to its NSD list as though it had been wiped. A refused command now counts as a failure.

- **Fixed:** Populate from Cluster never ran from the page, even in live mode, and then showed "Configuration populated successfully", also after an error. It now runs, and shows that panel only when the import succeeded.

- The release workflow no longer deletes old releases or their tags. It kept the newest 3, counting prereleases, so cutting an rc would have removed the oldest release.

- **Security:** CORS headers now go only to an origin on this server's own port. Any web app on a loopback address could read the page, and with it the auth token. `binpath` for PATH setup must be absolute directories that ordinary users cannot write to, since it is added to sudo's `secure_path` on every node. Host and SSH user names starting with `-` are refused, and command previews escape their values.

- **Behavior changes from the hardening review.** `apply-cluster-config` marks its operation as an error when any step fails (it reported success), and no longer runs `grafanabridge disable` for a caller that does not send `grafana_bridge`; the MCP tool `start_cluster_config_apply` gains that argument. The page and the MCP client treat a stream that ends without `done` as a failure. Removing the package fails if the service cannot be stopped. `build-pkg.sh` fails on a missing packaging tool or an unknown argument, and builds correctly under a restrictive umask.

- The help page, README, man page and release notes now describe S3 in place of Swift, the Grafana Bridge, sudo's `secure_path` and the 421 response, and verify the RPM with `rpm --checksig`.

- **Packages install without network access.** Flask, waitress and their dependencies now ship inside the RPM and DEB (`/usr/lib/scale-guinstall/vendor`, versions pinned with hashes in `packaging/requirements.lock`). Before, the install scripts ran `pip` against PyPI: offline, the RPM reported success with a server that could not start, and the DEB was left half-configured. The packages no longer depend on `python3-venv` or `pip`. Upgrading removes the old `venv/` (while the service is running it is kept, with a message to restart). Building the packages now needs network access and Python 3.10+.

- **Release packaging:** the RPM is always built in the rpm 4 format. Built in the format rpm 6 defaults to, as on GitHub's current `ubuntu-latest`, it passed the release check but looked unsigned on EL8 and EL9. The check now rejects such an RPM.

- **Release packaging:** DEBs are now signed (`debsigs`) and checked with `debsig-verify` before publishing; releases attach `scale-guinstall-debsig-policy.pol`, and the README says how to verify a DEB. The DEB is built with gzip members so it can be signed.

- **Release packaging:** fixed prerelease versions. `v1.4.0-rc.1` was packaged as `1.4.0.rc.1`, which rpm and dpkg sort after `1.4.0`, so the final release would not have upgraded over it. It is now `1.4.0~rc.1`; release filenames keep the tag's form.

- **Release packaging:** the release now fails on an unsigned package (`rpm --checksig` exits 0 for one), on a release note naming a file that was not built, and on a missing release file. The signing key reaches the signing script through the environment instead of being written into it.

- **Release packaging:** the RPM installs `scale-server.py` 0644 like the DEB, the DEB no longer ships a stray `control.bak`, and CI builds both formats and compares their paths and modes.

- New `/api/stream/ces/suspend` and `/api/stream/ces/resume` endpoints and MCP tools `start_ces_suspend` and `start_ces_resume` (`mmces node suspend -N <nodes> --stop` and `mmces node resume -N <nodes> --start`, dry run by default), following IBM's 6.0.1 offline upgrade procedure. An offline upgrade needs them: the toolkit refuses to designate a protocol node offline until CES is suspended on it.

- `--skip ssh` is now the default for the install and deploy phases and their pre/post-checks, and for the upgrade precheck, run and postcheck (new, ticked checkbox on the Upgrade page): `/api/stream/phase` and the MCP `start_phase` tool apply it unless `skip_ssh=false` is passed (the web page's checkbox was already ticked). `upgrade showversions` never receives it.

- Rebuilt the CLI walkthrough from a real run. `docs/walkthroughs/cli/install-run` (player, GIF, cast and narration, 16 chapters, 6:27) shows the `spectrumscale` commands of the 2026-10-05 installation in order, with lines quoted from the toolkit's own output, replacing the edited terminal overview, which moved to `docs/archive/`. Its commands and output come from a capture file (`_build/captures/2026-10-05-run.json`); the builder resolves each quoted line against it and fails if one is missing, so nothing on screen is hand-typed. Honest detail is left in (the expected `FATAL`/`WARN` lines, the install retries, one `ASYNC FAILED` line in the deploy log whose cause was not investigated, the SMB `TIPS` status). Per-line timing was not recorded, so pacing is generated. The other three players are byte-identical.

- Reorganized the docs into three walkthroughs and an archive. `docs/walkthroughs/` now has one folder each for the GUI, MCP and CLI walkthroughs (a page, a chapter player, a GIF and a narration script per recording) behind a single index, next to the unchanged `docs/techzone-runbook.md`. The six original GIF/cast pairs, the three older TechZone walkthrough pages, the old MCP narration scripts, the capture log and the previous cleanup report moved to `docs/archive/` with their known corrections; nothing was deleted, and files were moved with `git mv` so history follows them. The generator and its sources moved to `docs/walkthroughs/_build/` (`build_recordings.py` is now `build.py`, writing each output beside its track and reading the original casts from the archive); rebuilding reproduces the existing casts, players and timings byte for byte, and the GIFs validate unchanged. Old links to `docs/recordings/...`, `docs/narration-*.md` and the `docs/*walkthrough*.md` pages no longer resolve; all links inside the repository were updated.

- Fixed the page's config autosave retrying a failed save every second with no limit and no visible sign. When `POST /api/config` fails (found live on an installer node where the backend ran as a user that cannot write `/var/lib/scale-guinstall`: HTTP 500, "Permission denied"), the page re-sent the same request each tick for as long as its state differed from the last saved copy, filling the console with identical errors while the user was never told that nothing was being persisted. A failed save now backs off (2s, doubling to a 60s cap), shows a "Configuration is not being saved" banner carrying the server's own error message, and clears the banner and resets the delay on the next successful save. The 409 conflict handling is unchanged.

- Fixed the GUI keeping the `/tmp/scale-pkg/installer/spectrumscale` placeholder as its toolkit path on an installer node where the toolkit is already extracted under `/usr/lpp/mmfs`. The detected path was only offered in a banner on the Prepare Software page, so every other panel (found live applying protocols on a fresh environment) previewed and ran the wrong binary until someone clicked "Apply & skip to Step 4". The page now probes `/api/probe/mmfs` at load, and when it finds an extracted toolkit it uses that path everywhere. It does not override a path you already changed (Settings, or a different Prepare working directory), and it does nothing when a version is installed but the toolkit is not yet extracted.

- **Security:** the CORS origin check was a prefix match (`startswith("http://localhost")`), so an `Origin` of `http://localhost.evil.com` or `http://127.0.0.1.evil.com` received `Access-Control-Allow-Origin`. Because the public `/` page embeds the auth token, a hostile page could read the token cross-origin and then call any mutating endpoint on a backend reachable at localhost (for example through the SSH tunnel) — reproduced before fixing. The origin is now parsed and must be `http` with an exactly-matching loopback hostname (`localhost`, `127.0.0.1`, `::1`). Separately, nothing validated the `Host` header (DNS rebinding); every request — public pages and CORS preflights included — is now refused with `421` unless its `Host` is one of those names. `SCALE_GUINSTALL_ALLOWED_HOSTS` (comma-separated) adds names for unusual port-forward setups so the check cannot lock anyone out. Regression tests added (the exploit cases fail on the previous code).

- Previously silent failures now surface as errors (behavior changes). `_sudo_listdir` raises instead of returning `[]` when the listing times out or `ls` fails, so a failed listing no longer reads as an empty directory — it used to surface as "No version directories found" (`/api/probe/mmfs`), "No .md5 files found" (checksum), or an empty `/api/browse/files` result; all five callers now report the real error. `list-devices` warns when an `lsblk` size cannot be parsed instead of silently reporting 0. The MCP client turns a `data:` line that cannot be decoded into an explicit error event (it used to be dropped, so a corrupted or truncated stream could look like an operation that ended without an error), and the page does the same in its three SSE readers and when a device list fails to parse. Handlers reviewed and left as-is on purpose: optional-import detection, a missing config file on first run, client disconnects mid-stream, interpreter-discovery fall-throughs, and the page's five best-effort handlers (localStorage, banner chips, a status hint).

- Hooks and CI: the pre-commit hook uses a private `mktemp` directory instead of fixed `/tmp` filenames, runs ruff when installed, and its forbidden-pattern guard now covers the MCP package; the pre-push hook also runs the MCP server tests. CI gains a `ruff` job (new `ruff.toml`), a `bandit` job (medium and above, plus B110/B112 for swallowed exceptions, which the grep guard cannot see), the forbidden-pattern guard over the MCP package, and least-privilege `permissions: contents: read`.

- Small behavior-preserving cleanups: `contextlib.suppress` for the best-effort temp-file cleanup in the config save path, `zip(..., strict=True)` in `_parse_table` (the two lists are built together, so the invariant is now enforced), a string default for the `PORT` environment variable, `startswith` with a tuple, and an unused import removed from the MCP tests.

- Fixed `GET /api/stream/test-connection` (and the MCP `test_connection` tool and Populate page's Test Connection button) failing with "SSH connection failed (exit 255)" and no output on a fresh TechZone environment, where `list_devices` reached the same nodes. Two causes: (1) it hard-defaulted to `-p 22` and `root@`, overriding the ssh config every other SSH-based endpoint relies on — the nodes' sshd there is on port 2223 (`port="2223"` made the old code work); `user` and `port` are now optional and only passed to ssh when supplied, in the endpoint, the MCP tool (defaults `""`), and the Populate page (inputs no longer pre-filled with root/22). (2) It ran only `mmgetstate -a` and reported any non-zero exit as an SSH failure, though ssh passes the remote command's own exit status through (e.g. `itzuser` without root: `mmgetstate: Permission denied`, exit 126). It now checks reachability first with a plain `true`, then runs `mmgetstate -a` separately and reports a non-zero exit as a warning that includes the command's output. Regression tests added on both sides.

- Fixed `start_cluster_config_apply` / `apply-cluster-config` appending `-N <node>` to `spectrumscale config perfmon` when a `perfmon_node` was supplied. Toolkit 6.0.1.1's `config perfmon` accepts only `-r on|off` (found live on a fresh install: "Unrecognized arguments: '-N', '<node>'", which left performance monitoring unconfigured while the rest of the call succeeded), and it places the collector itself. The backend now rejects a non-empty `perfmon_node` up front with a clear error — before claiming the operation slot or running any command — instead of passing it through; the MCP tool no longer has a `perfmon_node` parameter (its docstring wrongly called it required); and the Cluster Settings page's dead reads of a nonexistent `perfmon-querynode` field and the `perfmon_node` it always sent as an empty string are removed. Regression tests added on both sides.

- Added Grafana Bridge support: `POST /api/stream/grafanabridge` (`spectrumscale grafanabridge enable|disable`) and `GET /api/list/grafanabridge` (`spectrumscale grafanabridge list`), plus `start_grafanabridge`/`list_grafanabridge` MCP tools. Confirmed against the real toolkit's own `-h` output (`grafanabridge {enable,disable,list}`, no extra flags on any subcommand) rather than guessed — the Grafana Bridge isn't bundled as RPM media in the base install tree, but its Ansible roles (`grafana_bridge_install`/`_configure`/`_verify`) and toolkit verb are. Like `enable nfs|smb|s3`, this only stages the setting in the cluster definition; per IBM's 6.0.1 docs and the toolkit's own `install` output (`Grafana node is …`), a subsequent `install` — not `deploy` — installs it on the pmcollector node, after which it still needs manual configuration. Also wired into the bundled `apply-cluster-config` endpoint and the Cluster Settings page (new toggle alongside Call Home/Performance Monitoring/File Audit Logging), matching the existing callhome/perfmon/fileaudit dual-path pattern (standalone endpoint for MCP, bundled flag for the web UI's single "Apply" action). Since staging happens on the Cluster Settings page but installation only happens at Install, added an info banner on Protocol Services' "Step 3: Deploy Protocol Services" linking back to Cluster Settings. It first said to stage before Deploy; corrected to say Install is the phase that installs it and that an already-run Install must be re-run, since Deploy doesn't add it.

- Added `autoBuildGPL` to `postconfig/mmchconfig` / `start_mmchconfig_tunables`'s allowlist, alongside `maxFilesToCache`/`maxStatCache`/`pagepool`/`maxMBpS` — `mmchconfig autoBuildGPL=yes|no` controls whether GPFS auto-rebuilds the GPL portability layer after a kernel upgrade. Same no-`-i` treatment as the existing tunables (it only takes effect on the next kernel-triggered rebuild, not immediately). Added a UI info banner on the Install & Deploy page, right after Step 1 (Run Install), pointing users to these tunables — this is the earliest point they can actually be applied, since `mmchconfig` needs a cluster to exist and cluster + filesystem creation both happen inside the single `install` toolkit run with no exposed stopping point in between.

- Corrected `postconfig/mmchconfig` / `start_mmchconfig_tunables` to persist `maxFilesToCache`, `maxStatCache`, `pagepool`, and `maxMBpS` without blindly appending `-i`. These settings now explicitly report that affected GPFS filesystems must be unmounted and the GPFS daemon restarted during planned maintenance before the new values are active; the tuning call never performs that disruptive work itself.

- `postconfig/profiled` now configures both interactive-shell PATH and sudo's separate `secure_path`: the same MCP/UI call creates `/etc/profile.d/gpfs.sh` plus `/etc/sudoers.d/gpfs-path` on every selected node. The sudoers content is written with mode `0440` to a temporary file, validated with `visudo -cf`, and moved into place only after validation succeeds.

All notable changes to Scale GUInstall are documented here.

Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Versions follow [Semantic Versioning](https://semver.org/).

---

## [1.3.0] — 2026-09-23

### Added
- MCP parity for the web UI's "Post Configuration" page: `start_profiled`, `start_guiuser`, `start_mmchconfig_tunables`, `start_healthinterval`, `start_nfs_core_dump`, `start_afmgateway`. All six backend endpoints (`postconfig/profiled`, `postconfig/guiuser`, `postconfig/mmchconfig`, `postconfig/healthinterval`, `nfs-core-dump`, `postconfig/afmgateway`) had been wired into the web UI for a while but never exposed via MCP, and none had dry-run/operation-buffer support at all — same class of gap as the pre-fix `config populate`/`callhome`. `dry_run` defaults to `False` on all six (unlike newer endpoints, which default `True`) specifically because the existing web UI calls never send this param — defaulting `True` would have silently turned every existing "run for real" button into a no-op. Also fixed a latent ordering bug in `afmgateway` found while adding this: it validated `nfs_target`/S3 field presence *after* already running `mmcrfileset`, so a request missing those fields left an orphaned fileset behind; validation now happens before any command runs.
- `POST /api/stream/protocols/config` (`spectrumscale config protocols -f <fs> -m <mountpoint> [-i <interface>] [-e <export_ip_pool>]`) and `POST /api/stream/protocols/enable` (`spectrumscale enable <protocol> ...`), plus `start_protocols_config`/`start_protocols_enable` MCP tools. Found as a real, previously-invisible gap live: a successful `spectrumscale deploy` only installs and activates CES infrastructure (packages, CES daemon, GUI, perfmon) — it never runs either of these itself, so NFS/SMB/S3 stay "Disabled" in `node list` even after a clean install+deploy. Checked the web UI's "Protocols" page first and confirmed it's pure mockup (NFS/SMB/Object toggles, CES IP fields) with zero backend wiring — these endpoints are genuinely new work, not a duplicate of something already implemented. Flags confirmed against the real toolkit's own `-h` output rather than guessed.
- `--ephemeral_port_range` added to `_ALLOWED_GPFS_FLAGS` — found live via `install --precheck`'s own WARN recommending `./spectrumscale config gpfs --ephemeral_port_range 60000-61000`, which this backend rejected as an "Unrecognised flag" before the fix. Shared allowlist, so this also unblocks it via `start_cluster_config_apply`'s `gpfs_flags`.
- `POST /api/stream/callhome` (`spectrumscale callhome enable|disable`) + `start_callhome` MCP tool. Found as a real gap live: `install --precheck` FATALs when call home is enabled (the toolkit's default since 5.0.0) but never configured, and there was previously no way to disable it through this backend — the only existing call-home path, `start_cluster_config_apply`'s `callhome` flag, only ever enables it as part of a broader config-apply, and the underlying GET-based `/api/stream/callhome` endpoint it called into had no dry-run or operation-buffer support at all (same class of gap as the pre-fix `config populate`). Rebuilt as its own POST+JSON endpoint with dry-run/operation-buffer support, and correctly checks the command's real exit code rather than reusing the shared `_gen_callhome` helper's yield-from pattern, which doesn't surface `rc` to its caller — `cluster-config-apply`'s existing usage of that helper has a latent bug where it marks the whole operation "success" even if the callhome/perfmon/fileaudit step inside it failed; left alone here since fixing it is out of scope for this endpoint.
- Post-upgrade finalization support, closing the gap where `spectrumscale upgrade run` only upgrades packages and deliberately never activates the new functionality: `POST /api/stream/postupgrade/release-latest` (`mmchconfig release=LATEST -i`) and `POST /api/stream/postupgrade/filesystem-version` (`mmchfs <device> -V full|compat`), each with dry-run/operation-buffer support and its own MCP tool (`start_release_latest`, `start_filesystem_version`). Kept as their own dedicated endpoints rather than folded into the existing tunables-only `/api/stream/postconfig/mmchconfig` (allowlisted to `maxFilesToCache`/`maxStatCache`/`pagepool`/`maxMBpS`), since bumping the cluster's effective release level or a filesystem's on-disk format is a much more consequential, semi-irreversible action than a runtime performance tunable.
- `POST /api/stream/upgrade/offline-nodes` (`spectrumscale upgrade config offline -N <node1,node2,...>`) + `start_upgrade_offline_nodes` MCP tool, for designating specific nodes to skip the toolkit's automatic rolling/online upgrade during `upgrade run` — confirmed against IBM's documented toolkit behavior, including that there's no corresponding "mark online again" subcommand to build a reverse of this against.
- `config populate` (`spectrumscale config populate -N <node>`) gained `dry_run`/operation-buffer support and a `start_config_populate` MCP tool, bringing it in line with every other mutating endpoint — it previously always ran for real with no dry-run option at all.
- `POST /api/stream/gpfs/shutdown` / `POST /api/stream/gpfs/startup` (`mmshutdown -N <nodes>` / `mmstartup -N <nodes>`) + `start_gpfs_shutdown`/`start_gpfs_startup` MCP tools. Discovered as a real prerequisite live against the cluster: `upgrade config offline` refuses a node whose GPFS daemon is still running ("cannot be designated for offline upgrade until the GPFS daemon running on the node is stopped"), and `upgrade run` deliberately never restarts GPFS on an offline-designated node afterward — both ends of that lifecycle needed their own endpoint.
- MCP server setup guide expanded beyond Claude Code/Desktop: `mcp-server/README.md`'s "Configure" section now has dedicated instructions for Codex CLI (`~/.codex/config.toml`) alongside Claude Code, plus a general note that any MCP-compliant client works the same way since `scale-guinstall-mcp` is a standard stdio server, not something built for one client specifically. Root `README.md`'s MCP section updated to match.

### Changed
- `apply-cluster-config`'s `perfmon` param now defaults to `True` (on) instead of `False` — the user's explicit preference, since every gpfs_flags/callhome/perfmon/fileaudit value this endpoint touches is always applied explicitly on each call rather than left unchanged, so a call made only to set an unrelated gpfs flag was silently also turning performance monitoring off. `callhome` and `fileaudit` still default to `False`.
- `postconfig/profiled` (`start_profiled`) reworked from a local `cp` on the installer node to SSH per cluster node — found live while trying it: GPFS binaries don't need PATH help from this script on the installer node, which already knows its own binary paths; the actual GPFS cluster nodes are where users log in and run mmXXX commands by hand. Now takes a required `nodes` list and creates `/etc/profile.d/gpfs.sh` on each one over SSH, matching the pattern `list_devices`/`test_connection` already use for reaching remote nodes. **Breaking**: `start_profiled` now requires a `nodes` argument it didn't take before. The web UI's Environment Setup panel gained a "Target Nodes" field (pre-filled from Node Configuration) to match.

### Fixed
- `start.sh`'s Python/pip install suggestions were too generic to be directly actionable: the "no Python found" message now suggests the interpreter and its matching pip package together (`sudo apt install python3.11 python3.11-pip` / `sudo yum install ...`), and the "pip missing" message now names the pip package matching whichever interpreter `$PYTHON` actually resolved to (e.g. `python3.12-pip`) instead of the generic `python3-pip`, which can map to a different version than the one in use.
- `GET /api/stream/test-connection`'s `mmgetstate -a` check failed with "command not found" every time — found live while confirming GPFS came back up after a real offline upgrade. A non-interactive `ssh` session doesn't source the profile that puts `/usr/lpp/mmfs/bin` on `PATH`, so the bare `mmgetstate` command it ran never resolved, even though the node itself had GPFS running fine. Now invoked via the full `MMFS_BIN` path, matching every other `mm*` command in the file.
- `upgrade run` failed with "An unexpected error occurred" every time every node was designated offline — found live while testing a real parallel-offline upgrade end to end. In that mode the toolkit prompts an interactive `Do you want to continue the parallel offline upgrade process? [y/N]` confirmation, and `/api/stream/phase` had no way to answer it: `stream_process`'s default `/dev/null` stdin makes the prompt hit EOF instead of hanging, so the toolkit exited with a generic fatal error rather than running. `/api/stream/phase` and `start_phase` gained a `confirm` param that answers `y` when set.
- Hardening pass (security review, silent-failure audit, git hook coverage, doc drift), second pass following the earlier one in 1.2.0:
  - `.mcp.json` was never in `.gitignore` — every commit this project has made so far manually excluded it by staging files individually, but a future `git add -A` would have committed it. Now automatic.
  - Local `core.hooksPath` was pointing at a dead path left over from before this repo moved to its current location, so `.githooks/pre-commit` and `.githooks/pre-push` have been silently not running on this machine — not a repo-file bug (git config isn't tracked), fixed locally by repointing it at the portable relative path `.githooks`, same as the setup the README already documents.
  - `mcp-server/README.md`'s "v1 tool scope" section still described the CES protocols, call home, GPFS shutdown/startup, post-upgrade finalization, and all six "Post Configuration" tools as backlog/not-yet-exposed — all had shipped since that section was last updated. Rewritten to match current scope; `node-identity` is the one real remaining gap.
  - `packaging/scale-guinstall-mmfs.sh`: quoted `$PATH` per shellcheck SC2086.
  - Added a `pip-audit` job to CI (dependency vulnerability scanning), isolated into its own venv after the first version audited the runner's global environment and false-positived on GitHub's pre-installed tooling — nothing found on the project's actual dependencies.
  - Baseline scan found no injection risks (no `shell=True`/`os.system`/`eval`/unsafe `yaml.load`/`pickle`), no hardcoded secrets, no bad permissions, and no unguarded bare `except`. `os.path` vs `pathlib` usage throughout `scale-server.py` is flagged but deliberately not touched — too large/risky a refactor for this pass given how much of the file's path-validation logic is built around it.

---

## [1.2.0] — 2026-09-22

### Added
- New `mcp-server/` package: an MCP server that lets an AI agent (Claude Code, Claude Desktop) drive `scale-server.py` as tools — a second, parallel interface alongside the web UI, not a replacement for it. It's a thin, stateless HTTP+SSE client of the existing backend, reached over the same manually-set-up SSH tunnel as the browser; it holds no cluster state of its own. All 19 read-only endpoints are exposed as freely-callable tools, plus a new `check_operation` tool. The 7 mutating endpoints (node config, NSD add, cluster config apply, install/deploy/upgrade phases, setup, format-disk, kill) are exposed as `start_*`/`kill_spectrumscale` tools that default to a server-side dry run and must be explicitly told not to.
- New `start_nsd_clear` MCP tool + `POST /api/stream/nsd-clear` backend endpoint (`spectrumscale nsd clear -f`, verified against a real `nsd clear -h` before implementing — no arguments besides `-f`/`--force`), for wiping the toolkit's entire staged NSD list in one shot. All-or-nothing: there's no per-NSD delete tool yet, since the toolkit's own `nsd list` output doesn't expose per-NSD names through this backend's current parsing — only the disk/server/usage/failureGroup fields callers need to re-add.
- Backend support for the above, usable independent of MCP: every mutating endpoint now accepts a `dry_run` flag that validates inputs and reports what would run without ever spawning a subprocess (new SSE event type `"dryrun"`), and a new single-slot operation buffer (`GET /api/operation/current`) tracks the one mutating operation allowed to run at a time — including which client (web UI or MCP) started it — so a second attempt from either interface while one is in flight gets a clear "busy" response instead of silently colliding. `stream_process()` also gained a `finally: proc.kill()` safety net so an abandoned SSE connection (e.g. an MCP client that reads one event and disconnects) can no longer leave its child process running or orphaned — a latent gap that predates MCP but became far more likely to hit with a fire-and-forget caller in the picture. Caught and fixed a follow-on bug in that same safety net during testing: `proc.kill()` alone left a zombie process behind (confirmed via `ps`) because nothing reaped it — added the matching `proc.wait()`, mirroring the pattern the pre-existing timeout branch already used.

### Fixed
- A real, long-running mutating operation (e.g. `install`) could get its child process killed mid-run for no reason related to the operation itself: the MCP client's shared `httpx.AsyncClient` used one flat 30-second timeout for every request, including the read side of a fire-and-forget mutating call's background drain — so a toolkit phase that legitimately went quiet for longer than 30s (which `install`/`deploy` routinely do) raised `httpx.ReadTimeout`, abandoning the connection, which `stream_process()`'s abandoned-connection safety net (added for reaping zombies from genuinely-abandoned test connections) then treated as a signal to kill the still-running, still-useful child. Confirmed concretely: retrying the same install with no MCP timeout in place let it run its full toolkit sequence to completion. `ScaleBackendClient.open_stream()` now opens with no read timeout specifically (connect/write/pool stay bounded, so an unreachable backend still fails fast) instead of changing the shared client's default for every request. This is the narrow "interim guard" from `docs/long-running-operations-plan.md`, not the full fix that plan describes — the backend's kill-on-abandon behavior is deliberately left alone, since removing it without also restructuring who keeps draining a child's stdout once its HTTP watcher disconnects would trade a loud failure (killed process) for a silent one (child blocks forever on a full stdout pipe, invisible anywhere). Also: the MCP background drain task now logs instead of silently discarding an exception if the connection is lost for a genuinely different reason.
- The same class of danger existed for the web UI, independent of the MCP fix above: none of the documented or generated SSH tunnel commands included any SSH keepalive options — README, the man page, help.html, the Settings page's tunnel helper, and (caught in a follow-up pass) the tunnel commands `start.sh` and the packaged `scale-guinstall` wrapper both print at startup. An idle NAT or firewall between a workstation and the installer node can silently drop the raw tunnel connection during the long quiet stretches install/deploy/upgrade phases normally have — which the backend sees as an abandoned request and responds to the same way, by killing the still-running command. The web UI's own `fetch()`-based streaming has no client-side timeout of its own (confirmed by reading it), so this was purely a documentation/generated-command gap, not a code bug — every tunnel command now includes `-o ServerAliveInterval=30 -o ServerAliveCountMax=3`. The wrapper's startup message also had the same stale "open Scale-GUInstall.html directly" guidance already fixed elsewhere in `start.sh` — fixed there too.

### Fixed
- Every one of the 8 dry-run-aware mutating code paths (setup, node config's per-node and summary lines, cluster-config-apply's config-gpfs/call-home/perfmon/file-audit steps, NSD add, format-disk, and the generic phase runner) yielded the exact same `"success"`-typed, real-completion-worded event whether or not anything actually ran — because a dry run's `stream_process()` call always returns `rc=0`, and every caller's `if rc == 0:` branch never checked `dry_run` before picking its message. Found by testing `start_setup`'s dry run against a real cluster over the new MCP server and seeing `"[OK] Installation service setup complete."` immediately after a line stating the command was never executed. New `sse_final_status()` helper picks between a real `"success"` event and a `"dryrun"`-typed one (reusing the type `stream_process()` itself already emits) so a consumer that only checks event type — the MCP server, or any future non-web client — can never mistake dry-run validation for confirmation that something executed.

### Fixed
- Repository hardening pass (security review, silent-failure audit, git hook coverage, doc drift): `_build_nsd_add_cmd`'s disk path now uses `_VALID_DEVICE_PATH_RE` and `stream_nsd_add`'s toolkit path now uses `resolve_path()`/`_sudo_isfile()`, matching the stricter validation every other endpoint in the file already uses for the same kind of value — the old `_SAFE_PATH_RE` check let `..` traversal and non-`/dev/` paths through. A saved config file that exists but fails to parse (corruption, not just "nothing saved yet") is now logged and surfaced via a `warning` field on `GET /api/config`, instead of silently being treated as an empty config and overwritten on the next save. `stream_node_identity`'s certificate-validity `days` field now reports invalid input as an explicit error like its sibling fields, instead of silently substituting a default. Two empty JS `catch {}` blocks (device-list parsing, ansible-check SSE parsing) now log a console warning instead of discarding parse failures with no trace. `start.sh` no longer falls back to piping `curl`/`wget` output for `get-pip.py` into the interpreter with no integrity check if `pip install` fails — it now fails with instructions to install `pip` via the OS package manager instead. `packaging/debian/{postinst,prerm,postrm}` are now covered by `shellcheck` in both the pre-commit hook and CI (previously the only shell scripts in the repo not linted). Documented the deliberate choice to run the systemd service as root with no sandboxing directives as [ADR 0001](docs/adr/0001-service-runs-as-root-no-systemd-sandboxing.md), rather than leaving it looking like an oversight. Updated the man page (waitress mention, `venv/` now installs waitress too) and `help.html` (the same "open the served URL, not the file" clarification already made in the README/man page earlier, plus troubleshooting entries for stale-token 401s and the config-conflict banner) to match current behavior.

---

## [1.1.0] — 2026-08-17

### Added
- Cluster Upgrade page is now real: **Pre-upgrade Check**, **Run Upgrade**, **Post-upgrade Check**, and a new **Show Versions** button (replacing the dead "Upgrade Protocols" button) call the actual `spectrumscale upgrade {precheck,run,postcheck,showversions}` subcommands via `/api/stream/phase`, instead of a `setTimeout`-simulated terminal with fabricated output and wrong command flags (`--precheck`/`--upgrade-protocols` — `spectrumscale upgrade` takes a positional subcommand, not flags; `run` already upgrades GPFS, S3, NFS, SMB, HDFS, and Performance Monitoring together, confirmed against the real `spectrumscale upgrade -h`). **Run Upgrade** is gated behind a confirmation dialog. The Target Version and Upgrade Method panels are marked reference-only, since `upgrade run` takes no arguments for them.
- `testConnection()` on the Populate from Cluster page is likewise now real: a new `/api/stream/test-connection` endpoint runs `sudo -n ssh -p <port> <user>@<node> mmgetstate -a` and reports actual SSH/GPFS state, replacing a fake `[OK] SSH connection successful` timer. Also wires up the previously-decorative `pop-user`/`pop-port` fields into the real call.
- Per-process auth token, generated fresh at startup and injected into the page only when the backend serves it itself: every `/api/*` call now requires it, closing a CSRF-shaped hole where any page open in the same browser could hit the backend's unauthenticated GET endpoints (no CORS preflight required for a "simple" GET request) to execute privileged commands. A page opened as a local `file://` copy has no token and gets a clean 401 on any real backend call, though Dry Run still works fully since it never touches the backend. The frontend attaches the token by wrapping `fetch()` once at load rather than threading a header through the ~25 individual call sites by hand.
- Config autosave: the GUI's working state (nodes, NSDs, filesystem, protocols, cluster name, toolkit path) is now autosaved to the backend (`/var/lib/scale-guinstall/config.json`, mode 0600 in a mode 0700 directory) roughly once a second and restored automatically on the next page load — closing a tab or restarting the browser no longer loses in-progress work. Writes are optimistically locked via a revision counter; a genuine conflict (two tabs/sessions open at once) pauses autosave and shows a banner instead of silently overwriting the other session's work, keeping the current tab's unsaved edits intact. Dry Run is always re-forced on after a restore regardless of what was saved, so autosave can never silently resume into live mode. Separate from the existing manual Export/Import Config buttons, which remain the way to back up or move a configuration to a different installer node.
- First test suite for the project: a pytest suite (`tests/`, wired into CI and the pre-push hook) covering NSD-add flag construction, GPFS pool/usage validation, `PHASE_CMDS` shape (including a regression guard for the `upgrade` positional-subcommand fix above), and the `_VALID_*_RE` validation regex boundary cases. Required extracting the NSD-add validation/flag-building logic out of `stream_nsd_add()`'s SSE generator into standalone functions (`_build_nsd_add_cmd()`, `_nsd_pool_usage_error()`) so it could be tested without mocking Flask/subprocess/sudo — verified behavior-preserving via the new tests and a live before/after smoke test.

### Changed
- Backend now runs under `waitress` by default instead of Flask's development server, falling back to the dev server with a warning if `waitress` isn't installed. Uncovered and fixed a real incompatibility in the process: waitress enforces PEP 3333 and rejects an application setting the `Connection` response header, which crashed every SSE endpoint with a 500 the instant it was in front — that header (a workaround for a Werkzeug dev-server-specific keep-alive hang, see 1.0.26) is now only sent on the Werkzeug fallback path.
- CORS no longer allows the `file://` (null-origin) origin — the frontend must be served by the backend to make real API calls (see auth token above), which removes the need to support that origin at all.

---

## [1.0.27] — 2026-08-08

### Added
- "Find .zip here" button next to the Zip Archive Path field on Prepare Software Step 1: lists `.zip` files already on the installer node in the directory portion of the current path, via a new `GET /api/browse/files?dir=&ext=` endpoint (reuses the existing `_sudo_listdir` helper). Selecting one fills the field with the full path. A native `<input type="file">` picker can't work here — this app is normally used from a workstation over an SSH tunnel, so the browser and the installer node running `unzip` are different filesystems; this lists the *remote* directory server-side instead.

---

## [1.0.26] — 2026-08-07

### Fixed
- Bulk NSD wipe (`wipefs` over SSH) hung after the first disk finished successfully, never moving on to the next one. The actual cause: every SSE streaming response explicitly set `Connection: keep-alive`, and Werkzeug's development server (which this backend always runs on) can get stuck servicing the *next* request on a reused persistent connection after a chunked streaming response — the previous request completes cleanly server-side, but the following one on the same connection never gets serviced, which looks exactly like a hang from the browser's side. Reproduced directly: with `keep-alive`, a second back-to-back request to the same SSE endpoint reliably hung; switching to `Connection: close` (a fresh TCP connection per request — free on loopback, negligible over an SSH tunnel) fixed it in six consecutive test requests. `stream_process()` also gained an optional `timeout` parameter (bounded read via `select()`, killing the process if the deadline is hit) as defense-in-depth against the separate, real risk that `ssh` doesn't close stdout until everything a remote command left running exits too — applied to the wipefs, TLS-identity `scalectl` import, and fake-NSD `truncate`/`fallocate` calls. Existing `stream_process()` callers without a timeout keep the original unbounded behavior.

---

## [1.0.25] — 2026-08-07

### Added
- Local setup-run history on Prepare Software Step 4: `spectrumscale setup` is a one-shot config command with no persistent process to check status of (it writes config and exits, on the Ansible-based toolkit), so rather than detect node state, the app now remembers whether *it* has completed a setup run for a given installer IP — success/failure and when — shown just below the IP field. Tracked per-IP in `localStorage`, clearly labeled "remembered in this browser only" since it reflects runs made through this app in this browser, not configuration state on the node itself.
- Header badge (next to the cluster status, visible from every page) built on the same local history: **Install Service: Run** (green) if setup has succeeded at least once for any installer IP in this browser, **Not Run** (red) otherwise.
- "In cluster" flag on Node Configuration: clicking **Load from cluster** now also cross-checks the loaded nodes against the live GPFS cluster (`mmlscluster`, via the existing `/api/probe/cluster-nodes` endpoint) and marks any that are already live cluster members with a green badge next to the hostname. Informational only — no delete/remove action is offered, since `mmdelnode` has real destructive prerequisites (quorum, NSD ownership) that this app doesn't attempt to validate. Fails silently if the live-cluster check itself fails (e.g. no cluster yet), so it never blocks the primary load.

---

## [1.0.24] — 2026-08-05

### Changed
- Clearer NSD button/heading wording to distinguish the two "add" steps: the form's **Add NSD** button is now **Add to Configured NSDs** (stages an NSD into the local list) under a **Define NSD Disk** heading, and the apply action is **Apply to Cluster Definition** (runs `spectrumscale nsd add`). The flow now reads Disk Discovery → Define NSD Disk → Configured NSDs → Apply to Cluster Definition.

### Added
- Header activity indicator: a badge in the top bar shows **Running…** (amber, pulsing) while any command is streaming and **Done** (green) or **Error** (red) briefly when it finishes, then auto-hides. A counter keeps it accurate across overlapping/parallel commands (e.g. the multi-node device scan). Wired into the shared streaming paths, so it covers prepare steps, node add, NSD add, format, populate, cluster config, and device discovery.

---

## [1.0.23] — 2026-08-04

### Changed
- In "Configure the filesystem in the IBM Storage Scale GUI" mode, the NSD `usage` is now also deferred to the Scale GUI (which sets usage/pool when it builds the filesystem): the Usage field is hidden and `spectrumscale nsd add` omits `-u`, so the command is the bare `nsd add -p <server> <device>`. The Usage column shows `—` in the Configured NSDs table, and the backend/stanza treat usage as optional. Turning the mode off restores full usage/pool/failure-group control.

---

## [1.0.22] — 2026-08-03

### Added
- "Configure the filesystem in the IBM Storage Scale GUI" toggle at the top of the NSD Storage page (default **on**). When on, this installer adds bare NSDs — no storage pool, failure group, or filesystem — and skips its own Filesystem step (the Filesystem nav item is hidden and the NSD page's Next button goes straight to Protocol Services). The filesystem is created later in the Scale management GUI. Turn it off to configure pool/failure group and use the installer's Filesystem step. `spectrumscale nsd add` omits `-fg`/`-po`/`-fs` in this mode, the backend treats the failure group as optional, and the Configured NSDs table shows `—` for pool and failure group (rather than implying a `system` pool) when neither is set.
- The Add NSD Disk form now auto-suggests the next failure group as the next multiple of 10 above the highest one already configured (1 for the first NSD) — so new disks land in a fresh failure group (e.g. after 1 and 2 it suggests 10, then 20) instead of reusing or sitting adjacent to an existing one. The value is still editable.
- Block-device discovery on NSD Storage now runs `lsblk` (via `/api/stream/list-devices`, `sudo -n ssh <node> lsblk -b -P -o NAME,SIZE,TYPE,FSTYPE,MOUNTPOINT,MODEL`) across every NSD-role node in parallel, returning structured records (new `devices` SSE event) with size, type, filesystem, mount point, and model. Sudo elevates the local ssh client to root before it connects, since GPFS clusters rely on passwordless root-to-root SSH trust.
- Discovered devices are shown in a selectable table (checkbox per row, select-all, sortable Node/Device/Size/Type columns). Only disks ≥ 32 GB are listed by default, with a "Show devices under 32 GB" toggle. Devices that carry a filesystem or are mounted are flagged **In use** and cannot be selected, so a running OS/data disk can't be wiped by accident.
- Multi-select devices and configure them all at once into NSDs: usage type, failure group (**Auto** assigns one per node, or a manual value), storage pool, filesystem, and an optional `wipefs -a` format step (reuses `/api/stream/format-disk`, gated by Dry Run and a confirmation dialog). Configured NSDs are pushed into the Configured NSDs table; the manual Add NSD Disk form remains for backup-server assignment and edits.
- Model column in the NSD Storage device discovery table (from `lsblk` MODEL)
- EMS, Call Home, and Archive EE are now editable inline as columns in the Configured Nodes table (previously only settable when first adding a node)

### Changed
- NSD Storage page: the run action is split into its own **Apply NSDs to Cluster** panel (command preview + button + terminal, always visible), and the **Stanza File Preview** is now a collapsible panel — collapsed by default and moved to the bottom as an informational reference.
- `/api/stream/list-partitions` (which parsed `/proc/partitions`) is replaced by `/api/stream/list-devices`; the per-row "Use & Format" action is replaced by the multi-select bulk-configure flow.
- Help opens in a named tab and its "Back to app" link now returns to the existing app tab (closing the Help tab) instead of loading a second copy of the app inside the Help tab; falls back to normal navigation when Help was opened directly.
- Node Configuration redesigned: the Configured Nodes table (with a prominent **Load from cluster** button) is now at the top so current state is visible first, followed by Bulk Import, with Add Single Node collapsed at the bottom. The redundant read-only "Role Assignment" card grid is removed — roles are edited only inline in the table.

### Fixed
- NSD pool/usage validation: metadata can only live in the `system` pool, so a non-system storage pool may only hold `dataOnly` NSDs. Selecting `dataAndMetadata`, `metadataOnly`, or `descOnly` now locks the Storage Pool field to `system` (in both the manual Add NSD form and the bulk-configure flow) so an invalid pool can't be entered; only `dataOnly` allows naming a custom pool. The invalid combination is still rejected by the backend and a validation guard as a backstop, instead of letting the toolkit fail with `FATAL: An NSD cannot be used for dataAndMetadata and be in the <pool> pool`. The default `system` pool is stored as empty, so `-po` is omitted from the command entirely.
- `spectrumscale nsd add` used the wrong option flags and failed with `error: ambiguous option: -f could match -fs, -fg`. Corrected to the toolkit's actual flags: `-fg` (failure group, was `-f`), `-po` (pool, was `-t`), `-fs` (filesystem, previously stanza-only), and `-s` (secondary/backup servers, was `-b`). The bogus size flag is dropped entirely — the toolkit reads the device size itself, and `-s` had meant secondary server, not size. Both the backend command and the frontend preview are fixed.

---

## [1.0.21] — 2026-08-02

### Fixed
- "List Partitions" on the NSD Storage page could hang indefinitely — the SSH call only bounded the initial TCP connect phase (`ConnectTimeout=10`), not authentication or a connection that goes silent after being established (e.g. a slow reverse-DNS lookup on the remote `sshd`, or a dropped connection with no FIN/RST). Added `BatchMode=yes` (fail fast instead of waiting on a prompt) and `ServerAliveInterval=5`/`ServerAliveCountMax=2` (detect and kill a stalled connection within ~10s) to this and the two other SSH call sites in `scale-server.py` (NSD file-backed disk creation, node identity certificate push), which had the same gap.

---

## [1.0.20] — 2026-08-02

### Fixed
- "Back to app" link in `help.html` 404'd when the app was loaded through the backend server (`http://127.0.0.1:5001/`) — the relative link resolves to `/Scale-GUInstall.html`, but only `/` had a route. Added `/Scale-GUInstall.html` as an alias route serving the same content.

---

## [1.0.19] — 2026-08-02

### Added
- CI `security-guard` job and a matching local pre-commit check: fails the build on `shell=True`, unsafe `pickle`/`yaml.load`/`eval`, bare `except:` (silent-failure regression), or an `innerHTML` template literal that interpolates a value without routing it through the `h()` escape helper
- Always-visible Dry Run toggle in the top header, synchronized with the existing Settings-page toggle; turns red with a **LIVE** label when disabled
- `help.html` — a standalone in-app help/reference page (getting started, Dry Run explanation, page-by-page guide, remote access, troubleshooting) linked from a new **Help** button in the header; served by `scale-server.py` at `/help.html` and packaged in both RPM and DEB
- README screenshots (Dashboard, Node Configuration, NSD Storage, Install & Deploy, Settings) under `docs/screenshots/`
- Styled hover tooltip for the collapsed icon-rail sidebar, replacing the native browser `title` tooltip — appears instantly, matches the app's dark theme, and is positioned via JS so it isn't clipped by the sidebar's `overflow-x: hidden`

### Fixed
- CI `python-check` job used the deprecated `ast.Constant.s` accessor, removed in Python 3.12+; switched to `ast.Constant.value`

### Removed
- "AFM Gateway" checkbox/column from Node Configuration. The `spectrumscale` install toolkit has no node-add flag for it — the role was silently dropped from `node add` on the backend and never wired to the AFM Gateway post-configuration panel, so checking it did nothing. AFM gateway designation still works as intended via the Post Configuration → AFM Gateway panel (`mmafmconfig -N <node>`), which is unaffected. Can be reintroduced as a real node role if the toolkit ever adds support.

---

## [1.0.18] — 2026-08-02

### Changed
- Collapsing the sidebar on desktop (>960px) now shrinks it to a 56px icon rail instead of sliding it fully off-screen. Section labels, item text, and count badges hide; icons stay visible and centered, each with a hover tooltip naming the page. Mobile drawer behavior (≤960px) is unchanged.

---

## [1.0.17] — 2026-07-16

### Fixed
- Concurrency guard no longer fails open: if the pgrep process check itself fails or times out, spectrumscale commands are refused with an explicit error instead of silently proceeding as if nothing were running
- `/api/spectrumscale/running`, `/api/spectrumscale/kill`, and `/api/setup-service/status` return HTTP 500 with an error field when the process check fails, instead of reporting "nothing running" / "not running"; the Step 4 badge shows grey **Unknown** and the Settings panel shows the error instead of a false "[OK]"
- Setup service restart refuses to proceed when the service state cannot be determined

### Changed
- Pre-commit hook and CI now shellcheck `enable-ssh-forwarding.sh` and the `.githooks/` scripts, and validate the embedded JavaScript with `node --check` (new `js-check` CI job)

---

## [1.0.16] — 2026-07-14

### Added
- `packaging/enable-ssh-forwarding.sh` — enables local SSH TCP forwarding via an `/etc/ssh/sshd_config.d/60-scale-guinstall.conf` drop-in when the directory exists (falls back to in-place edit of `sshd_config`), validates with `sshd -t` before reloading; shipped in RPM/DEB at `/usr/lib/scale-guinstall/`
- Concurrency guard: the backend refuses to start a `spectrumscale` command while another toolkit invocation is running, listing the conflicting PIDs — concurrent runs corrupt the cluster definition
- Settings → Running Toolkit Processes panel: Check Running lists toolkit CLI processes; Kill All terminates them (TERM, then KILL after 2s) — never touches the backend service or GPFS daemons
- Setup service status badge on Prepare Software Step 4 — green Running / red Not running, auto-checked on page load and after Start/Restart; detects the toolkit's `installer.snap.py` daemon
- Restart Service button on Step 4 — stops the setup daemon and re-runs `spectrumscale setup -s <ip>`
- Review Node Configuration after a successful populate now imports the populated nodes via `spectrumscale node list` before navigating, instead of landing on a blank table

### Fixed
- `config populate` hung forever when a cluster definition already existed: the toolkit's overwrite prompt was waiting on stdin nobody could see. All backend subprocesses now default stdin to `/dev/null` (prompts fail visibly), and the Overwrite checkbox — previously not sent to the backend at all — now answers the prompt with y/n
- Removed `--skip ssh` from the Populate page — `spectrumscale config populate` does not support it (`--skip nsd` remains)

### Documentation
- SSH forwarding docs corrected: appending `AllowTcpForwarding local` to the end of `sshd_config` does **not** override an earlier `no` (sshd is first-match-wins); README, man page, and `start.sh` hint now recommend the `sshd_config.d` drop-in or in-place edit

---

## [1.0.15] — 2026-07-13

### Added
- Committable local git hooks in `.githooks/` (pre-commit: py_compile + shellcheck + HTML markers; pre-push: pre-commit checks plus package builds when tools are present); enable with `git config core.hooksPath .githooks`

### Security
- Escape backend URL with `h()` in the "Backend not reachable" banner (last unescaped user-controlled `innerHTML` interpolation)

### Changed
- Narrow broad `except Exception: pass` probes in `find_compliant_python()` / `_parse_python_version()` to expected failure types (`OSError`, `TimeoutExpired`, `ValueError`) so genuine bugs surface instead of being swallowed
- Add `# shellcheck shell=sh` directive to `scale-guinstall-mmfs.sh` so the sourced profile.d snippet lints cleanly

---

## [1.0.14] — 2026-07-13

### Security
- `_diagnose_path` no longer includes a root-privileged directory listing in error messages for paths outside `/usr/lpp/mmfs` — prevents using the setup endpoint's `bin` parameter to list root-only directories such as `/root`
- All backend `sudo` invocations now use `sudo -n` (non-interactive) — a missing `NOPASSWD` rule fails immediately with a clear diagnostic instead of hanging the request thread on a hidden password prompt

### Fixed
- Toolkit detection failed on nodes where `/usr/lpp/mmfs/<version>` is root-only: filesystem checks (`isfile`/`isdir`/`listdir`) now run via `sudo`, and the probe searches `ansible-toolkit/`, `installer/`, and the version root for `spectrumscale`
- Setup step error messages now explain *why* the toolkit path check failed (sudo unavailable, path is not a regular file, or path missing — with a listing of the nearest existing directory under `/usr/lpp/mmfs`) instead of a misleading bare "not found"
- All `sudo` filesystem checks have a 10-second timeout so a stale NFS mount cannot wedge a request thread

### Documentation
- README and man page now document the passwordless sudo (`NOPASSWD`) requirement
- README and man page document `/etc/profile.d/scale-guinstall-mmfs.sh` installed by the packages
- Man page gains SSH tunnel troubleshooting for `administratively prohibited` (AllowTcpForwarding)
- `start.sh` banner shows the AllowTcpForwarding fix hint
- Added `.gitignore` (`__pycache__/`, `dist/`, packaging build dirs)

---

## [1.0.13] — 2026-07-13

### Added
- `packaging/scale-guinstall-mmfs.sh` — profile.d script that appends `/usr/lpp/mmfs/bin` to `$PATH`; installed to `/etc/profile.d/` by both RPM and DEB packages so `mm*` commands are available in interactive shells after install
- `start.sh` now prints an SSH tunnel hint (`ssh -L 5001:127.0.0.1:5001 <user>@<node>`) in the startup banner
- `/api/probe/cluster-nodes` endpoint — parses `sudo mmlscluster` node table and returns hostnames as JSON
- "Load from cluster" button on Populate page fetches cluster nodes and populates a dropdown for the Existing Cluster Node field

### Changed
- All `mm*` subprocess calls in the backend now use the full absolute path `/usr/lpp/mmfs/bin/<cmd>` via a `mmcmd()` helper — `sudo` no longer requires `/usr/lpp/mmfs/bin` to be in root's PATH
- Commands updated: `mmlscluster`, `mmchconfig`, `mmhealth`, `mmcrfileset`, `mmafmconfig`, `mmlinkfileset`
- CCR status check streams full `mmlscluster` output to the terminal (previously only the grepped Repository line); Repository type badge now shows **CCR Enabled**, **Repository: \<type\>**, or **CCR Not Found**

---

## [1.0.12] — 2026-07-08

### Fixed
- NSD usage field now validated against the IBM allowlist (`dataAndMetadata`, `dataOnly`, `metadataOnly`, `descOnly`, `logOnly`) before reaching the CLI — previously any string was forwarded to `spectrumscale nsd add -u`, producing a confusing toolkit error instead of a clean backend message
- "Add backup server" button now reappears after removing a backup row when at the 7-row limit; previously the button stayed hidden even after rows were deleted

---

## [1.0.11] — 2026-07-08

### Added
- Storage Pool field in Add NSD Disk form — maps to `-t <pool>` CLI flag and `pool=` stanza field; blank defaults to the system pool
- Filesystem field in Add NSD Disk form — written to the stanza as `filesystem=<name>`
- Up to 7 backup servers per NSD — dynamic list replaces the single backup dropdown; rows added with "+ Add backup server" and removed individually; all backups passed as `-b nsd2,nsd3,...` and included in `servers=` in the stanza
- Backups and Pool columns in the Configured NSDs table
- Backend validates each backup hostname, enforces the 7-backup limit, and validates pool name against GPFS name regex

### Changed
- `spectrumscale nsd add` command now runs once per disk using CLI flags (`-p`, `-b`, `-u`, `-f`, `-t`, `-s`) instead of a stanza file; stanza preview remains as an informational reference

---

## [1.0.10] — 2026-07-08

### Added
- Disk Discovery panel on NSD Storage page combines List Partitions and Create Simulated NSD File into a single segmented-button panel, positioned immediately after the destructive-operation warning
- Create Simulated NSD now runs the command on the selected NSD server node via SSH, eliminating the need to run it locally on the installer node
- Node selector in Create Simulated NSD is populated from configured nodes; NSD-role nodes are labelled `(NSD)` for clarity
- SSH User field (default: `root`) controls the remote login user; command preview updates live to show the full `ssh user@node "..."` form
- Backend validates `node` and `ssh_user` parameters and shell-quotes all path and size arguments in the remote command

### Changed
- Segmented control buttons use explicit `#0f62fe` blue fill/outline states, visible in both dark and light mode

---

## [1.0.9] — 2026-07-07

### Added
- Client Only checkbox in Add Single Node form — when selected, disables and unchecks incompatible roles (NSD, Protocol, GUI, Gateway, EMS, Call Home, Archive EE); only Admin, Manager, and Quorum remain selectable
- Inline node table enforces the same restriction: incompatible role checkboxes are dimmed and non-interactive for client-only nodes
- Toggling Client Only on an existing node strips any incompatible roles already assigned

### Fixed
- NSD server and backup server dropdowns in Add NSD Disk now populate when navigating to the NSD Storage page, even if nodes were configured before visiting it

---

## [1.0.8] — 2026-07-07

### Documentation
- Add firewall and SSH server requirements section to README
- Document `AllowTcpForwarding local` in `sshd_config` as the correct setting for enabling `ssh -L` tunnels on hardened RHEL/CentOS servers
- Clarify that port 5001 requires no firewall rule for the SSH tunnel — only port 22 (SSH) needs to be reachable
- Correct direct-access note: opening port 5001 in the firewall has no effect without also rebinding Flask to `0.0.0.0`; if done, restrict to specific workstation IP via `--add-rich-rule`

---

## [1.0.7] — 2026-07-06

### Security
- Validate `server_ip` against hostname/IP regex before passing to `spectrumscale setup`
- Validate `node` in `/api/stream/populate` before passing to `spectrumscale config populate -N`
- Validate `nodes` in `/api/stream/postconfig/healthinterval` — must be `all` or a valid hostname
- Validate `org_name`, `ca_cn`, `cluster_name` against a safe character set before interpolation into openssl `-subj` string (prevents X.509 field injection via `/`)
- Shell-quote `tls_dir` and certificate paths in remote SSH command using `shlex.quote` (prevents remote shell injection)
- Validate `ssh_user` against `[A-Za-z0-9._-]` before constructing `user@host` SSH targets
- Validate `perfmon_node` and `fileaudit_fs` in both individual endpoints and `apply-cluster-config`
- Validate `username` against `[A-Za-z0-9._-]` and `role` against an explicit allowlist in `/api/stream/postconfig/guiuser`
- Validate AFM gateway `fs`, `fileset`, `node`, and `mode` before GPFS commands; `mode` restricted to `{ro, rw, sw, iw, lg}`

### Changed
- Extract shared `_gen_callhome`, `_gen_perfmon`, `_gen_fileaudit` generator helpers — individual endpoints and `apply-cluster-config` both delegate to them, eliminating duplicated command construction
- Move `import glob`, `import tempfile` to module top level; remove unused `import shutil`
- Replace `__import__("os").unlink(...)` with plain `os.unlink(...)`
- Remove redundant `import re as _re` inside `probe_mmfs` — module-level `re` already available
- Derive `_SKIP_SSH_PHASES` from `PHASE_CMDS` keys instead of duplicating them

---

## [1.0.6] — 2026-07-06

### Added
- Probe installer node network interfaces on Prepare page load via `/api/probe/interfaces`
- Detected IPs shown as clickable chips below the IP input in Step 4; single-IP nodes auto-fill the field
- Release install instructions clarified: download `RPM-GPG-KEY-scale-guinstall` alongside the RPM before importing (works air-gapped)

---

## [1.0.5] — 2026-07-06

### Added
- Probe /usr/lpp/mmfs on Prepare page load to detect installed IBM Storage Scale versions
- Detection banner shows a version selector (all detected x.y.z.w directories) and an editable toolkit path override for versions not yet extracted
- "Apply & skip to Step 4" sets the global toolkit path, updates the Step 4 setup command preview, and scrolls Step 4 into view
- Steps 1–3 can be skipped when Scale is already installed

---

## [1.0.4] — 2026-07-06

### Added
- RPM packages are now GPG-signed (RSA-4096); public key distributed as `RPM-GPG-KEY-scale-guinstall` in each release
- Install instructions updated to `rpm --import` the signing key — no more `--nogpgcheck` needed

---

## [1.0.3] — 2026-07-06

### Fixed
- Opening `http://127.0.0.1:5001` over an SSH tunnel now serves the app directly — Flask was returning 404 because no `/` route existed; the HTML had to be opened locally as a `file://` URL
- Backend URL auto-detects from `window.location.origin` when the page is served over HTTP, so no manual configuration is needed

### Added
- TLS-based node identity setup panel in Install & Deploy Step 2: generates a self-signed CA and per-node X.509 certificates using EC keys (`openssl ecparam prime256v1`), signs with Subject Alternative Names, and imports via `scalectl node config set --cert --key --chain`; optional SSH distribution and system trust store registration

---

## [1.0.2] — 2026-07-03

### Added
- Man page (`scale-guinstall(1)`) covering synopsis, options, environment, files, examples, and security notes
- README.md and CHANGELOG.md installed to `/usr/share/doc/scale-guinstall/` in both RPM and DEB packages
- Release workflow now extracts the matching changelog section automatically as the GitHub Release body

---

## [1.0.1] — 2026-07-03

### Security
- Validate `config gpfs` flags against an explicit allowlist — unrecognised flags are now rejected before reaching the subprocess
- Validate node hostnames against a strict regex (`[a-zA-Z0-9._-]`) before use in subprocess arguments or file paths
- Validate `mmchconfig` values against `[A-Za-z0-9.]+` regex to prevent malformed arguments
- Fix CORS handler: empty `Origin` header no longer produces `Access-Control-Allow-Origin: *`
- Clamp and safe-parse TLS certificate `days` field — bad input now falls back to default instead of raising a 500

### Fixed
- RPM `%post` script used bash `[[` syntax but was executed under `/bin/sh`; added `#!/bin/bash` shebang and switched to POSIX `[ ]`
- Debian `postinst` missing `-u` and `pipefail` flags — pip failures in pipelines were silently swallowed
- `bulkImport` arrow-function parameter `h` shadowed the global XSS-escape helper `h()`

### Changed
- `import re` moved to module top-level in `scale-server.py`; removed three inline imports and `__import__("re")` usage
- Installing via Package section moved before Getting Started in README — packaged install is the recommended production path
- README install commands use `<version>` placeholder instead of hardcoded `1.0.0`; added RHEL 8/9 AppStream note for `python3.11`

---

## [1.0.0] — 2026-06-28

### Added
- IBM Storage Scale 6.0.1 support: `scaleadmd enable` and `nodeid define` steps in Install & Deploy
- NFS core dump enable/disable panel in Post Configuration
- `--gplbin_dir` flag support in Cluster Settings
- Inline NSD edit (repopulates form and scrolls to input)
- Ansible version prerequisite check with ansible-core 2.24+ incompatibility warning
- Ubuntu locale prerequisite check
- CCR status check panel on Populate from Cluster page
- TLS-based node identity setup panel (generates CA + per-node certificates via openssl)
- `scale-server.py` Flask backend with SSE streaming for live command execution
- RPM and DEB packaging with isolated venv at `/usr/lib/scale-guinstall/venv`
- systemd unit (`scale-guinstall.service`) — installed but not enabled by default
- `start.sh` convenience launcher with automatic Python 3.10+ detection and Flask bootstrap
- SSH tunnel helper panel in Settings — generates `ssh -L` command and tests connection
- GitHub Actions CI workflow (python-check, shellcheck, html-check, build-deb, build-rpm)
- GitHub Actions release workflow — triggered on `v*.*.*` tags, creates GitHub Release with RPM + DEB + HTML assets
- Archive EE node role support in Node Configuration
- Admin checkbox column in Configured Nodes table
- Inline role checkboxes in Configured Nodes table
- `--skip-ssh` and `--skip-nsd` options in Install & Deploy and Populate from Cluster

### Security
- All user input rendered via `innerHTML` escaped with `h()` helper — XSS prevention throughout
- Terminal output uses `textContent` instead of `innerHTML`
- Credentials (GUI user passwords, S3 secret keys) sent via POST JSON body — never in URL query parameters
- Server binds to `127.0.0.1` only; CORS restricted to `localhost`, `127.0.0.1`, and `file://` origins
- No generic shell execution endpoint — all commands are explicit and allowlisted
- Filesystem paths validated against an allowlist of safe roots to prevent path traversal
- `binpath` inputs restricted to safe characters via regex
- SSH host key checking uses `accept-new` rather than disabling verification entirely

### Fixed
- Ephemeral port range `-e`, remote shell `-r`, and remote copy `-rc` flags not sent when value matched the pre-filled default
- Node list parser rewritten for actual `spectrumscale` output format
- Cluster config load: parse `is <value>` format and filter `None` values
- Duplicate `skipSsh` declaration causing script parse failure
- `start.sh` Python detection when system `python3` is below 3.10
- RPM version field: hyphens replaced with `.` to satisfy RPM version format rules

[Unreleased]: https://github.com/cdmaestas/Scale-GUInstall/compare/v1.0.21...HEAD
[1.0.21]: https://github.com/cdmaestas/Scale-GUInstall/compare/v1.0.20...v1.0.21
[1.0.20]: https://github.com/cdmaestas/Scale-GUInstall/compare/v1.0.19...v1.0.20
[1.0.19]: https://github.com/cdmaestas/Scale-GUInstall/compare/v1.0.18...v1.0.19
[1.0.18]: https://github.com/cdmaestas/Scale-GUInstall/compare/v1.0.17...v1.0.18
[1.0.15]: https://github.com/cdmaestas/Scale-GUInstall/compare/v1.0.14...v1.0.15
[1.0.2]: https://github.com/cdmaestas/Scale-GUInstall/compare/v1.0.1...v1.0.2
[1.0.1]: https://github.com/cdmaestas/Scale-GUInstall/compare/v1.0.0...v1.0.1
[1.0.0]: https://github.com/cdmaestas/Scale-GUInstall/releases/tag/v1.0.0
