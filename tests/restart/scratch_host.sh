#!/usr/bin/env bash
# scratch_host.sh — Reusable isolated Omnigent local host + server harness (074 Chunk 1 & Chunk 3)
#
# Mimics launchd ai.omnigent.host (KeepAlive: {SuccessfulExit: false}, exit timeout 5s)
# running `omnigent.host.service_entry --local` against a scratch OMNIGENT_DATA_DIR,
# OMNIGENT_CONFIG_HOME, OMNIGENT_BUILTIN_AGENT_DIRS, and a configured free port (!= 6767).
#
# Safety:
#   - Never touches live port 6767, ~/.omnigent, ~/Library/LaunchAgents, or launchd.
#   - Never calls `omnigent stop` or `omnigent server stop` (their untracked sweep hits :6767).
#   - Spawns the host with `env -i` so OMNIGENT_PROCESS_LOG_FILE is never inherited.
#
# Usage:
#   scratch_host.sh init      --dir DIR [--port PORT] [--bundle DIR] [--throttle SEC]
#   scratch_host.sh start     --dir DIR
#   scratch_host.sh kickstart --dir DIR [-k]
#   scratch_host.sh stop-host --dir DIR
#   scratch_host.sh stop-all  --dir DIR
#   scratch_host.sh status    --dir DIR
#   scratch_host.sh wait-ready --dir DIR [--timeout SEC]
#   scratch_host.sh launchctl --dir DIR <print|kickstart> [...]
#
# Environment fallback: SCRATCH_HOST_DIR can be set instead of passing --dir.

set -euo pipefail

PY3="/usr/bin/python3"
OMNIGENT_PY="${OMNIGENT_VENV_PYTHON:-$HOME/.local/share/uv/tools/omnigent/bin/python}"

if [[ ! -x "$PY3" ]]; then
  echo "ERROR: $PY3 not found" >&2
  exit 2
fi
if [[ ! -x "$OMNIGENT_PY" ]]; then
  echo "ERROR: omnigent venv python not found at $OMNIGENT_PY" >&2
  exit 2
fi

SUBCMD="${1:-}"
if [[ -z "$SUBCMD" ]]; then
  echo "Usage: $0 <init|start|kickstart|stop-host|stop-all|status|wait-ready|launchctl> --dir DIR ..." >&2
  exit 2
fi
shift

DIR="${SCRATCH_HOST_DIR:-}"
PORT=""
BUNDLE=""
THROTTLE="1.0"
KILL_FLAG="0"
TIMEOUT="60"
EXTRA_ARGS=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dir) DIR="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --bundle) BUNDLE="$2"; shift 2 ;;
    --throttle) THROTTLE="$2"; shift 2 ;;
    --timeout) TIMEOUT="$2"; shift 2 ;;
    -k) KILL_FLAG="1"; EXTRA_ARGS+=("$1"); shift ;;
    *) EXTRA_ARGS+=("$1"); shift ;;
  esac
done

if [[ -z "$DIR" ]]; then
  echo "ERROR: --dir DIR (or SCRATCH_HOST_DIR) is required" >&2
  exit 2
fi

# Resolve and guard DIR against touching ~/.omnigent or ~/Library/LaunchAgents
DIR=$("$PY3" -c '
import os, sys
d = os.path.realpath(os.path.abspath(sys.argv[1]))
home = os.path.realpath(os.path.expanduser("~"))
for forbidden in (os.path.join(home, ".omnigent"), os.path.join(home, "Library", "LaunchAgents"), home):
    if d == forbidden or (forbidden != home and d.startswith(forbidden + os.sep)):
        sys.stderr.write(f"FATAL: refusing unsafe scratch dir: {d}\n")
        sys.exit(9)
print(d)
' "$DIR")

case "$SUBCMD" in
  init)
    "$PY3" - "$DIR" "$PORT" "$BUNDLE" "$THROTTLE" "$OMNIGENT_PY" <<'PYEOF'
import json, os, socket, sys, uuid
from pathlib import Path

root = Path(sys.argv[1])
port_arg = sys.argv[2].strip()
bundle_arg = sys.argv[3].strip()
throttle = float(sys.argv[4])
omnigent_py = sys.argv[5]

def pick_free_port() -> int:
    for _ in range(50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            p = int(s.getsockname()[1])
            if p != 6767:
                return p
    raise RuntimeError("could not find free port")

if port_arg:
    port = int(port_arg)
    if port == 6767 or not (1024 <= port <= 65535):
        raise SystemExit(f"FATAL: unsafe or invalid scratch port: {port}")
else:
    port = pick_free_port()

for sub in ("data", "config", "tmp", "logs", "state", "workspace", "bundle/swarm"):
    (root / sub).mkdir(parents=True, exist_ok=True)

host_id = uuid.uuid4().hex
host_name = f"scratch-074-{port}"

config_yaml = f"""host:
  host_id: {host_id}
  name: {host_name}
providers:
  claude-subscription:
    cli: claude
    default: true
    kind: subscription
telemetry: false
"""
(root / "config" / "config.yaml").write_text(config_yaml, encoding="utf-8")

if bundle_arg:
    bundle_dir = Path(bundle_arg).resolve()
else:
    bundle_dir = root / "bundle" / "swarm"
    bundle_yaml = """spec_version: 1
name: swarm
description: Minimal scratch swarm coordinator for restartctl testing
executor:
  type: omnigent
  context_window: 200000
  config:
    harness: claude-sdk
prompt: |
  You are a minimal scratch swarm test agent.
  BUNDLE_SENTINEL: SCRATCH_BUNDLE_V1
  Always reply in one short plain line without using tools unless explicitly asked.
  If asked for the bundle sentinel, quote the exact BUNDLE_SENTINEL value above.
"""
    (bundle_dir / "config.yaml").write_text(bundle_yaml, encoding="utf-8")

run_entry_py = '''"""Isolated scratch wrapper around omnigent.host.service_entry --local."""
from __future__ import annotations

import functools
import os
import sys
from pathlib import Path

def _guard() -> int:
    data_dir = os.environ.get("OMNIGENT_DATA_DIR", "").strip()
    if not data_dir:
        raise SystemExit("FATAL: OMNIGENT_DATA_DIR must be set")
    real_data = os.path.realpath(data_dir)
    live_data = os.path.realpath(str(Path.home() / ".omnigent"))
    if real_data == live_data or real_data.startswith(live_data + os.sep):
        raise SystemExit(f"FATAL: refusing live OMNIGENT_DATA_DIR={real_data}")
    port = int(os.environ.get("SCRATCH_LOCAL_PORT", "0"))
    if port == 6767 or not (1024 <= port <= 65535):
        raise SystemExit(f"FATAL: refusing SCRATCH_LOCAL_PORT={port}")
    return port

def main() -> int:
    port = _guard()
    import omnigent.host.local_server as ls

    _orig_pick = ls.pick_local_port
    ls.pick_local_port = functools.partial(_orig_pick, preferred=port)
    ls._DEFAULT_LOCAL_PORT = port

    from omnigent.host import service_entry

    sys.argv = ["omnigent.host.service_entry", "--local"]
    return service_entry.main()

if __name__ == "__main__":
    raise SystemExit(main())
'''
(root / "run_service_entry.py").write_text(run_entry_py, encoding="utf-8")

supervisor_py = '''"""Launchd-like KeepAlive (SuccessfulExit=false) supervisor for scratch host."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(sys.argv[1]).resolve()
META = json.loads((ROOT / "meta.json").read_text(encoding="utf-8"))
STATE_FILE = ROOT / "state" / "supervisor.json"
CMD_FILE = ROOT / "state" / "command.json"
ACK_FILE = ROOT / "state" / "command_ack.json"
SUP_LOG = ROOT / "logs" / "supervisor.log"
HOST_LOG = ROOT / "logs" / "host-service.log"

EXIT_TIMEOUT_S = 5.0
THROTTLE_S = float(META.get("throttle_s", 1.0))

def log(msg: str) -> None:
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with SUP_LOG.open("a", encoding="utf-8") as fh:
        fh.write(f"{ts} {msg}\\n")

def build_clean_host_env() -> dict[str, str]:
    home = os.path.expanduser("~")
    clean_path = ":".join([
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
        "/usr/sbin",
        "/sbin",
        "/opt/homebrew/bin",
        "/opt/homebrew/sbin",
        f"{home}/.local/node26/bin",
        f"{home}/Library/pnpm",
        f"{home}/.local/bin",
    ])
    return {
        "HOME": home,
        "USER": os.environ.get("USER", ""),
        "LOGNAME": os.environ.get("LOGNAME", ""),
        "LC_CTYPE": "UTF-8",
        "LANG": "en_US.UTF-8",
        "PATH": clean_path,
        "TMPDIR": META["tmp_dir"],
        "OMNIGENT_DATA_DIR": META["data_dir"],
        "OMNIGENT_CONFIG_HOME": META["config_dir"],
        "OMNIGENT_BUILTIN_AGENT_DIRS": META["bundle_dir"],
        "OMNIGENT_HOST_ID": META["host_id"],
        "OMNIGENT_HOST_NAME": META["host_name"],
        "SCRATCH_LOCAL_PORT": str(META["port"]),
        "PYTHONUNBUFFERED": "1",
    }

def atomic_write_json(path: Path, data: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\\n", encoding="utf-8")
    os.replace(tmp, path)

def main() -> int:
    shutdown_requested = False
    wakeup_flag = False

    def _on_term(_signum, _frame):
        nonlocal shutdown_requested
        shutdown_requested = True

    def _on_usr1(_signum, _frame):
        nonlocal wakeup_flag
        wakeup_flag = True

    signal.signal(signal.SIGTERM, _on_term)
    signal.signal(signal.SIGINT, _on_term)
    signal.signal(signal.SIGUSR1, _on_usr1)

    proc: subprocess.Popen | None = None
    host_state = "stopped"
    last_exit_code: int | None = None
    last_exit_ts: float | None = None
    last_start_ts: float | None = None
    start_count = 0
    history: list[dict] = []

    def save_state() -> None:
        atomic_write_json(STATE_FILE, {
            "supervisor_pid": os.getpid(),
            "host_pid": proc.pid if (proc is not None and proc.poll() is None) else None,
            "host_state": host_state,
            "last_exit_code": last_exit_code,
            "last_exit_ts": last_exit_ts,
            "last_start_ts": last_start_ts,
            "start_count": start_count,
            "port": META["port"],
            "host_id": META["host_id"],
            "history": history[-30:],
        })

    def record_event(kind: str, **extra) -> None:
        ev = {"ts": round(time.time(), 3), "event": kind, **extra}
        history.append(ev)
        log(f"EVENT {json.dumps(ev, sort_keys=True)}")

    def start_host(reason: str) -> None:
        nonlocal proc, host_state, last_start_ts, start_count
        if proc is not None and proc.poll() is None:
            return
        env = build_clean_host_env()
        fh = HOST_LOG.open("ab")
        try:
            proc = subprocess.Popen(
                [META["omnigent_python"], str(ROOT / "run_service_entry.py")],
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=fh,
                stderr=fh,
                cwd=META["workspace_dir"],
            )
        finally:
            fh.close()
        start_count += 1
        host_state = "running"
        last_start_ts = round(time.time(), 3)
        record_event("host_started", pid=proc.pid, reason=reason, start_count=start_count)
        save_state()

    def stop_host(reason: str) -> dict:
        nonlocal proc, host_state, last_exit_code, last_exit_ts
        info: dict = {"was_running": False, "old_pid": None, "escalated_sigkill": False}
        if proc is None or proc.poll() is not None:
            host_state = "stopped"
            save_state()
            return info
        info["was_running"] = True
        info["old_pid"] = proc.pid
        record_event("host_sigterm", pid=proc.pid, reason=reason)
        try:
            proc.send_signal(signal.SIGTERM)
        except ProcessLookupError:
            pass
        deadline = time.monotonic() + EXIT_TIMEOUT_S
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            time.sleep(0.05)
        if proc.poll() is None:
            info["escalated_sigkill"] = True
            record_event("host_sigkill", pid=proc.pid, reason=reason)
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                pass
        rc = proc.poll()
        info["exit_code"] = rc
        last_exit_code = rc
        last_exit_ts = round(time.time(), 3)
        record_event("host_stopped", pid=proc.pid, exit_code=rc, reason=reason, escalated_sigkill=info["escalated_sigkill"])
        proc = None
        host_state = "stopped"
        save_state()
        return info

    log(f"supervisor started pid={os.getpid()} port={META[\x27port\x27]} data_dir={META[\x27data_dir\x27]}")
    start_host("initial_start")

    while not shutdown_requested:
        # Check for control command
        if CMD_FILE.exists():
            try:
                cmd = json.loads(CMD_FILE.read_text(encoding="utf-8"))
                CMD_FILE.unlink()
            except Exception as exc:
                log(f"bad command file: {exc}")
                cmd = None
            if cmd:
                req_id = cmd.get("req_id")
                action = cmd.get("action")
                result: dict = {"req_id": req_id, "action": action, "ok": True}
                if action == "kickstart_kill":
                    stop_info = stop_host("kickstart_kill")
                    start_host("kickstart_kill")
                    result["stop_info"] = stop_info
                    result["new_host_pid"] = proc.pid if proc else None
                elif action == "kickstart":
                    if proc is not None and proc.poll() is None:
                        result["noop"] = True
                        result["host_pid"] = proc.pid
                        record_event("kickstart_noop", pid=proc.pid)
                    else:
                        start_host("kickstart")
                        result["noop"] = False
                        result["new_host_pid"] = proc.pid if proc else None
                elif action == "stop_host":
                    result["stop_info"] = stop_host("stop_host")
                elif action == "shutdown":
                    result["stop_info"] = stop_host("shutdown")
                    shutdown_requested = True
                else:
                    result["ok"] = False
                    result["error"] = f"unknown action {action}"
                atomic_write_json(ACK_FILE, result)
                save_state()
                if shutdown_requested:
                    break

        # Reap host if it exited on its own
        if proc is not None:
            rc = proc.poll()
            if rc is not None:
                old_pid = proc.pid
                proc = None
                last_exit_code = rc
                last_exit_ts = round(time.time(), 3)
                host_state = "stopped"
                record_event("host_exited", pid=old_pid, exit_code=rc)
                save_state()
                if rc == 0:
                    # KeepAlive: {SuccessfulExit: false} -> stay stopped on exit 0!
                    record_event("keepalive_stay_stopped", exit_code=0)
                    save_state()
                else:
                    record_event("keepalive_restart_scheduled", exit_code=rc, throttle_s=THROTTLE_S)
                    save_state()
                    # Wait throttle unless shutdown/command arrives
                    end_t = time.monotonic() + THROTTLE_S
                    while time.monotonic() < end_t and not shutdown_requested and not CMD_FILE.exists():
                        time.sleep(0.1)
                    if not shutdown_requested and not CMD_FILE.exists():
                        start_host(f"keepalive_after_rc_{rc}")

        time.sleep(0.1)

    if proc is not None and proc.poll() is None:
        stop_host("supervisor_exit")
    log("supervisor exiting")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
'''
(root / "supervisor.py").write_text(supervisor_py, encoding="utf-8")

meta = {
    "root": str(root),
    "port": port,
    "base_url": f"http://127.0.0.1:{port}",
    "host_id": host_id,
    "host_name": host_name,
    "data_dir": str(root / "data"),
    "config_dir": str(root / "config"),
    "tmp_dir": str(root / "tmp"),
    "logs_dir": str(root / "logs"),
    "state_dir": str(root / "state"),
    "workspace_dir": str(root / "workspace"),
    "bundle_dir": str(bundle_dir),
    "pid_file": str(root / "data" / "local_server.pid"),
    "omnigent_python": omnigent_py,
    "throttle_s": throttle,
}
(root / "meta.json").write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8")
print(json.dumps(meta, indent=2, sort_keys=True))
PYEOF
    ;;

  start)
    "$PY3" - "$DIR" <<'PYEOF'
import json, os, subprocess, sys, time
from pathlib import Path

root = Path(sys.argv[1])
meta = json.loads((root / "meta.json").read_text(encoding="utf-8"))
state_file = root / "state" / "supervisor.json"

# Check if already running
if state_file.exists():
    st = json.loads(state_file.read_text(encoding="utf-8"))
    spid = st.get("supervisor_pid")
    if spid:
        try:
            os.kill(int(spid), 0)
            print(json.dumps({"already_running": True, "supervisor_pid": spid, "host_pid": st.get("host_pid")}))
            sys.exit(0)
        except OSError:
            pass

log_fh = (root / "logs" / "supervisor-stderr.log").open("ab")
try:
    p = subprocess.Popen(
        [sys.executable, str(root / "supervisor.py"), str(root)],
        stdin=subprocess.DEVNULL,
        stdout=log_fh,
        stderr=log_fh,
        start_new_session=True,
    )
finally:
    log_fh.close()

deadline = time.monotonic() + 5.0
while time.monotonic() < deadline:
    if state_file.exists():
        st = json.loads(state_file.read_text(encoding="utf-8"))
        if st.get("supervisor_pid") == p.pid and st.get("host_pid"):
            print(json.dumps({"started": True, "supervisor_pid": p.pid, "host_pid": st["host_pid"], "port": meta["port"]}))
            sys.exit(0)
    time.sleep(0.1)

raise SystemExit(f"ERROR: supervisor pid={p.pid} did not initialize state in 5s")
PYEOF
    ;;

  kickstart|stop-host)
    ACTION="kickstart"
    if [[ "$SUBCMD" == "kickstart" && "$KILL_FLAG" == "1" ]]; then
      ACTION="kickstart_kill"
    elif [[ "$SUBCMD" == "stop-host" ]]; then
      ACTION="stop_host"
    fi
    "$PY3" - "$DIR" "$ACTION" <<'PYEOF'
import json, os, signal, sys, time, uuid
from pathlib import Path

root = Path(sys.argv[1])
action = sys.argv[2]
state_file = root / "state" / "supervisor.json"
cmd_file = root / "state" / "command.json"
ack_file = root / "state" / "command_ack.json"

if not state_file.exists():
    raise SystemExit("ERROR: supervisor not started (no state/supervisor.json)")
st = json.loads(state_file.read_text(encoding="utf-8"))
spid = int(st["supervisor_pid"])
os.kill(spid, 0)

req_id = uuid.uuid4().hex
tmp = cmd_file.with_suffix(".json.tmp")
tmp.write_text(json.dumps({"req_id": req_id, "action": action}) + "\n", encoding="utf-8")
os.replace(tmp, cmd_file)
try:
    os.kill(spid, signal.SIGUSR1)
except OSError:
    pass

deadline = time.monotonic() + 15.0
while time.monotonic() < deadline:
    if ack_file.exists():
        try:
            ack = json.loads(ack_file.read_text(encoding="utf-8"))
            if ack.get("req_id") == req_id:
                print(json.dumps(ack, indent=2, sort_keys=True))
                sys.exit(0 if ack.get("ok") else 1)
        except Exception:
            pass
    time.sleep(0.05)

raise SystemExit(f"ERROR: supervisor pid={spid} did not ack {action} within 15s")
PYEOF
    ;;

  wait-ready)
    "$PY3" - "$DIR" "$TIMEOUT" <<'PYEOF'
import json, sys, time, urllib.request
from pathlib import Path

root = Path(sys.argv[1])
timeout_s = float(sys.argv[2])
meta = json.loads((root / "meta.json").read_text(encoding="utf-8"))
pid_file = Path(meta["pid_file"])
base_url = meta["base_url"]
want_host = meta["host_id"]
want_port = int(meta["port"])

t0 = time.monotonic()
deadline = t0 + timeout_s
health_at = None
online_at = None
last_err = ""

while time.monotonic() < deadline:
    try:
        if pid_file.exists():
            lines = pid_file.read_text(encoding="utf-8").strip().splitlines()
            if len(lines) >= 2 and int(lines[1]) == want_port:
                srv_pid = int(lines[0])
                with urllib.request.urlopen(f"{base_url}/health", timeout=2.0) as r:
                    if r.status == 200:
                        if health_at is None:
                            health_at = round(time.monotonic() - t0, 3)
                        with urllib.request.urlopen(f"{base_url}/v1/hosts", timeout=2.0) as hr:
                            body = json.loads(hr.read().decode("utf-8"))
                            hosts = body.get("hosts", body) if isinstance(body, dict) else body
                            for h in hosts:
                                hid = h.get("host_id") or h.get("id")
                                if hid == want_host and h.get("status") == "online":
                                    online_at = round(time.monotonic() - t0, 3)
                                    print(json.dumps({
                                        "ready": True,
                                        "server_pid": srv_pid,
                                        "port": want_port,
                                        "host_id": want_host,
                                        "health_s": health_at,
                                        "online_s": online_at,
                                    }, indent=2, sort_keys=True))
                                    sys.exit(0)
    except Exception as exc:
        last_err = str(exc)
    time.sleep(0.2)

raise SystemExit(f"ERROR: scratch host not ready within {timeout_s}s (health_s={health_at}, last_err={last_err})")
PYEOF
    ;;

  status)
    "$PY3" - "$DIR" <<'PYEOF'
import json, os, subprocess, sys, urllib.request
from pathlib import Path

root = Path(sys.argv[1])
meta = json.loads((root / "meta.json").read_text(encoding="utf-8"))
state_file = root / "state" / "supervisor.json"
st = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {}

def alive(pid):
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False

pid_file = Path(meta["pid_file"])
pf = None
if pid_file.exists():
    lines = pid_file.read_text(encoding="utf-8").strip().splitlines()
    pf = {"raw_lines": lines}
    if len(lines) >= 2:
        try:
            pf["pid"] = int(lines[0])
            pf["port"] = int(lines[1])
            pf["pid_alive"] = alive(pf["pid"])
        except ValueError:
            pass

lsof_out = subprocess.run(
    ["/usr/sbin/lsof", "-nP", f"-tiTCP:{meta['port']}", "-sTCP:LISTEN"],
    capture_output=True, text=True, check=False
).stdout.strip().splitlines()

health = None
hosts = None
try:
    with urllib.request.urlopen(f"{meta['base_url']}/health", timeout=2.0) as r:
        health = {"status": r.status, "body": r.read().decode("utf-8", errors="replace")}
except Exception as exc:
    health = {"error": str(exc)}

try:
    with urllib.request.urlopen(f"{meta['base_url']}/v1/hosts", timeout=2.0) as r:
        hosts = json.loads(r.read().decode("utf-8"))
except Exception as exc:
    hosts = {"error": str(exc)}

out = {
    "port": meta["port"],
    "host_id": meta["host_id"],
    "supervisor_pid": st.get("supervisor_pid"),
    "supervisor_alive": alive(st.get("supervisor_pid")),
    "host_pid": st.get("host_pid"),
    "host_alive": alive(st.get("host_pid")),
    "host_state": st.get("host_state"),
    "last_exit_code": st.get("last_exit_code"),
    "start_count": st.get("start_count"),
    "pid_file": pf,
    "port_listeners": [int(x) for x in lsof_out if x.isdigit()],
    "health": health,
    "hosts": hosts,
}
print(json.dumps(out, indent=2, sort_keys=True))
PYEOF
    ;;

  launchctl)
    # Launchctl-compatible adapter for Chunk 3 E2E (supports `print <target>` and `kickstart [-k] <target>`)
    LC_ACTION="${EXTRA_ARGS[0]:-}"
    case "$LC_ACTION" in
      print)
        "$PY3" - "$DIR" <<'PYEOF'
import json, os, sys
from pathlib import Path
root = Path(sys.argv[1])
state_file = root / "state" / "supervisor.json"
if not state_file.exists():
    print("\tstate = not running")
    sys.exit(0)
st = json.loads(state_file.read_text(encoding="utf-8"))
hpid = st.get("host_pid")
alive = False
if hpid:
    try:
        os.kill(int(hpid), 0)
        alive = True
    except OSError:
        alive = False
if alive:
    print("\tstate = running")
    print(f"\tpid = {hpid}")
else:
    print("\tstate = not running")
PYEOF
        ;;
      kickstart)
        if [[ "$KILL_FLAG" == "1" ]]; then
          exec "$0" kickstart --dir "$DIR" -k
        else
          exec "$0" kickstart --dir "$DIR"
        fi
        ;;
      *)
        echo "ERROR: unsupported launchctl subcommand: $LC_ACTION" >&2
        exit 2
        ;;
    esac
    ;;

  stop-all)
    "$PY3" - "$DIR" <<'PYEOF'
import json, os, signal, subprocess, sys, time, uuid
from pathlib import Path

root = Path(sys.argv[1]).resolve()
meta_path = root / "meta.json"
if not meta_path.exists():
    print(json.dumps({"stopped": True, "note": "no meta.json"}))
    sys.exit(0)
meta = json.loads(meta_path.read_text(encoding="utf-8"))
port = int(meta["port"])
assert port != 6767, "FATAL: port 6767"

# Read live server pid (read-only) so we can never signal it by mistake
live_pids = set()
live_pf = Path.home() / ".omnigent" / "local_server.pid"
if live_pf.exists():
    try:
        live_pids.add(int(live_pf.read_text().strip().splitlines()[0]))
    except Exception:
        pass
lsof_live = subprocess.run(["/usr/sbin/lsof", "-nP", "-tiTCP:6767", "-sTCP:LISTEN"], capture_output=True, text=True, check=False).stdout
for tok in lsof_live.split():
    if tok.isdigit():
        live_pids.add(int(tok))

def kill_pid(pid: int, grace_s: float = 5.0) -> bool:
    if pid <= 1 or pid == os.getpid() or pid in live_pids:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return False
    deadline = time.monotonic() + grace_s
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except OSError:
            return True
        time.sleep(0.05)
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass
    time.sleep(0.2)
    return True

killed = []

# 1. Ask supervisor to shut down cleanly (stops host first)
state_file = root / "state" / "supervisor.json"
cmd_file = root / "state" / "command.json"
ack_file = root / "state" / "command_ack.json"
if state_file.exists():
    st = json.loads(state_file.read_text(encoding="utf-8"))
    spid = st.get("supervisor_pid")
    hpid = st.get("host_pid")
    if spid:
        try:
            os.kill(int(spid), 0)
            req_id = uuid.uuid4().hex
            tmp = cmd_file.with_suffix(".json.tmp")
            tmp.write_text(json.dumps({"req_id": req_id, "action": "shutdown"}) + "\n", encoding="utf-8")
            os.replace(tmp, cmd_file)
            os.kill(int(spid), signal.SIGUSR1)
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline:
                try:
                    os.kill(int(spid), 0)
                except OSError:
                    break
                time.sleep(0.1)
            if kill_pid(int(spid), grace_s=2.0):
                killed.append(("supervisor", int(spid)))
        except OSError:
            pass
    if hpid and kill_pid(int(hpid), grace_s=5.0):
        killed.append(("host", int(hpid)))

# 2. Stop scratch server recorded in scratch pidfile (verify port == scratch port)
pid_file = Path(meta["pid_file"])
if pid_file.exists():
    lines = pid_file.read_text(encoding="utf-8").strip().splitlines()
    if len(lines) >= 2:
        try:
            srv_pid, srv_port = int(lines[0]), int(lines[1])
            if srv_port == port and kill_pid(srv_pid, grace_s=10.0):
                killed.append(("server_pidfile", srv_pid))
        except ValueError:
            pass

# 3. Stop any listener on scratch port
lsof_scratch = subprocess.run(["/usr/sbin/lsof", "-nP", f"-tiTCP:{port}", "-sTCP:LISTEN"], capture_output=True, text=True, check=False).stdout
for tok in lsof_scratch.split():
    if tok.isdigit():
        p = int(tok)
        if kill_pid(p, grace_s=5.0):
            killed.append(("port_listener", p))

# 4. Sweep any process whose command line explicitly contains this scratch root (e.g. scratch runners)
ps_out = subprocess.run(["/bin/ps", "-axo", "pid=,command="], capture_output=True, text=True, check=False).stdout
root_str = str(root)
for line in ps_out.splitlines():
    parts = line.strip().split(None, 1)
    if len(parts) == 2 and parts[0].isdigit():
        p = int(parts[0])
        cmd = parts[1]
        if root_str in cmd and p != os.getpid() and "stop-all" not in cmd:
            if kill_pid(p, grace_s=3.0):
                killed.append(("cmdline_sweep", p))

# 5. Final check
remaining = []
ps_after = subprocess.run(["/bin/ps", "-axo", "pid=,command="], capture_output=True, text=True, check=False).stdout
for line in ps_after.splitlines():
    parts = line.strip().split(None, 1)
    if len(parts) == 2 and parts[0].isdigit():
        p = int(parts[0])
        cmd = parts[1]
        if root_str in cmd and p != os.getpid() and "stop-all" not in cmd:
            remaining.append({"pid": p, "cmd": cmd})
lsof_after = subprocess.run(["/usr/sbin/lsof", "-nP", f"-tiTCP:{port}", "-sTCP:LISTEN"], capture_output=True, text=True, check=False).stdout.strip().splitlines()

print(json.dumps({
    "stopped": len(remaining) == 0 and len(lsof_after) == 0,
    "killed": killed,
    "remaining_procs": remaining,
    "remaining_port_listeners": lsof_after,
}, indent=2, sort_keys=True))
sys.exit(0 if (len(remaining) == 0 and len(lsof_after) == 0) else 1)
PYEOF
    ;;

  *)
    echo "ERROR: unknown subcommand: $SUBCMD" >&2
    exit 2
    ;;
esac
