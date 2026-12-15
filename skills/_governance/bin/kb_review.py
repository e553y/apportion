#!/usr/bin/env python3
"""Scheduled reviewer. Models return JSON; only this driver writes decisions.

No permission bypasses. Claude has no tools/MCP; Codex has a read-only sandbox,
no shell/plugins/apps/agents and no custom config. Evidence is opened by this
driver within the proposal's run directory and embedded with its digest.
"""
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
from datetime import datetime, timezone


def stamp():
    return datetime.now(timezone.utc).isoformat()


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".review-", dir=str(path.parent))
    with os.fdopen(fd, "w") as stream:
        json.dump(value, stream, indent=2)
        stream.write("\n")
    os.replace(tmp, path)


def run(argv, cwd=None, prompt=None, timeout=120):
    proc = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, start_new_session=True)
    try:
        stdout, stderr = proc.communicate(prompt, timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        stdout, stderr = proc.communicate()
        return {"command": argv, "code": 124, "stdout": stdout,
                "stderr": stderr + "\nReviewer timeout; process group killed"}
    return {"command": argv, "code": proc.returncode, "stdout": stdout, "stderr": stderr}


def evidence_files(bundle):
    """Only explicit file references inside the proposing run. No globbing."""
    files = []
    for proposal in bundle["proposals"]:
        if not proposal.get("verified"):
            continue
        root = Path(proposal["run"]).resolve()
        text = proposal.get("evidence", "")
        paths = re.findall(r"(?:/|reports/)[^\s`\"<>]+?\.(?:md|txt|json|jsonl|log|csv)(?=[:\s,;)]|$)", text)
        for ref in paths[:8]:
            path = Path(ref) if ref.startswith("/") else root / ref
            path = path.resolve()
            item = {"proposal_id": proposal["id"], "path": str(path)}
            try:
                path.relative_to(root)
                if any(x.lower() in (".ssh", ".aws", ".gnupg", "keychains", "secrets") for x in path.parts):
                    raise ValueError("secret-store path")
                if not path.is_file() or path.stat().st_size > 131072:
                    raise ValueError("missing or larger than 128 KiB")
                data = path.read_bytes()
                item.update(sha256=hashlib.sha256(data).hexdigest(), text=data.decode("utf-8"))
            except (ValueError, OSError, UnicodeError) as exc:
                item["unavailable"] = str(exc)
            files.append(item)
    return files


def old_candidates(bundle):
    lines = []
    for entry in bundle.get("entries", []):
        if entry.get("state") != "candidate":
            continue
        try:
            created = datetime.fromisoformat(entry["created"].replace("Z", "+00:00"))
            days = (datetime.now(timezone.utc) - created).days
        except (KeyError, TypeError, ValueError):
            continue
        if days >= 60 and entry.get("independent_runs", 0) <= 1:
            lines.append("- %s: %d days old, one independent run; still hidden, needs review." % (entry["id"], days))
    return "\n\nCandidates older than 60 days:\n" + "\n".join(lines) if lines else ""


def command(model):
    if model == "claude-opus-5-5":
        return ["claude", "-p", "--model", model, "--tools", "", "--strict-mcp-config",
                "--mcp-config", '{"mcpServers":{}}', "--setting-sources", "",
                "--permission-mode", "dontAsk", "--permission-prompts", "none",
                "--output-format", "json", "--no-session-persistence"]
    if model == "gpt-6-astra":
        return ["codex", "exec", "--ignore-user-config", "--skip-git-repo-check",
                "--sandbox", "read-only", "--disable", "shell_tool", "--disable", "apps",
                "--disable", "plugins", "--disable", "multi_agent", "-c", 'web_search="disabled"',
                "-m", model, "--json", "-"]
    raise ValueError("unsupported reviewer model: " + model)


def model_key(m):
    """Same loose key as swarmctl.model_key: case, provider prefix, [1m] suffix and separators ignored."""
    m = re.sub(r"[\s_]+", "-", (m or "").strip().lower()).split("/")[-1]
    return re.sub(r"[._]", "-", re.sub(r"\[[^\]]*\]$", "", m))


def same_model(requested, effective):
    """True when effective is the requested model, allowing a dated snapshot suffix (-YYYYMMDD)."""
    r, e = model_key(requested), model_key(effective)
    return bool(r) and (e == r or re.fullmatch(re.escape(r) + r"-\d{8}", e) is not None)


def codex_rollout_models(thread_id):
    """Models recorded in the Codex rollout for this exec thread; [] when the rollout cannot be found."""
    if not thread_id or not re.fullmatch(r"[0-9a-fA-F-]{8,64}", thread_id):
        return []
    home = Path(os.environ.get("CODEX_HOME") or str(Path.home() / ".codex"))
    found = sorted((home / "sessions").glob("*/*/*/rollout-*%s.jsonl" % thread_id))
    models = set()
    for path in found[:1]:
        with path.open(errors="replace") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("type") == "turn_context" and (row.get("payload") or {}).get("model"):
                    models.add(row["payload"]["model"])
    return sorted(models)


EVIDENCE_SECRET_FILE = ".evidence-secret"


def reviewer_evidence_hmac(secret, rid, reviewer_model, source, effective):
    """HMAC-SHA256 matching swarmctl.reviewer_evidence_hmac."""
    msg = json.dumps(
        {"review_id": rid, "reviewer_model": reviewer_model, "source": source, "effective": list(effective)},
        sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hmac.new(secret.strip().encode("utf-8"), msg, hashlib.sha256).hexdigest()


def sign_evidence(value, rdir, rid):
    """Attach the per-review HMAC to driver-made effective_model_evidence."""
    ev = value.get("effective_model_evidence")
    secret_path = Path(rdir) / EVIDENCE_SECRET_FILE
    if not isinstance(ev, dict) or not secret_path.is_file():
        return
    try:
        secret = secret_path.read_text().strip()
    except OSError:
        return
    if secret and ev.get("source") and isinstance(ev.get("effective"), list) and ev["effective"]:
        ev["hmac"] = reviewer_evidence_hmac(secret, rid, value.get("reviewer_model"), ev["source"], ev["effective"])


def decision(result, model):
    """Parse the reviewer's JSON. Authority follows the model that EXECUTED, not the requested flag or the
    model's self-label (item 010 saw a requested-Opus launch actually run Sonnet), so effective model is checked."""
    if result["code"]:
        raise ValueError("reviewer exited %s" % result["code"])
    if model.startswith("claude"):
        envelope = json.loads(result["stdout"])
        if envelope.get("is_error") or envelope.get("permission_denials"):
            raise ValueError("reviewer error or permission request: " + envelope.get("result", ""))
        effective = sorted((envelope.get("modelUsage") or {}).keys())
        if not any(same_model(model, m) for m in effective):
            raise ValueError("effective model %s does not include requested %s; decision not trusted" % (effective or "unknown", model))
        evidence = {"source": "claude modelUsage", "effective": effective}
        text = envelope.get("result", "")
    else:
        events = [json.loads(line) for line in result["stdout"].splitlines() if line.strip()]
        if any(e.get("type") in ("turn.failed", "error") for e in events):
            raise ValueError("reviewer turn failed")
        items = [e["item"] for e in events if e.get("type") == "item.completed"]
        if any(i.get("type") not in ("agent_message", "reasoning") for i in items):
            raise ValueError("unexpected reviewer tool use")
        thread = next((e.get("thread_id") for e in events if e.get("type") == "thread.started"), None)
        effective = codex_rollout_models(thread)
        if effective and not any(same_model(model, m) for m in effective):
            raise ValueError("effective model %s does not include requested %s; decision not trusted" % (effective, model))
        evidence = {"source": "codex rollout turn_context" if effective else "codex -m flag only (rollout not found)",
                    "thread_id": thread, "effective": effective}
        text = [i["text"] for i in items if i.get("type") == "agent_message"][-1]
    value = json.loads(text)
    if not isinstance(value, dict) or value.get("reviewer_model") != model:
        raise ValueError("reviewer_model missing or mismatched")
    value["effective_model_evidence"] = evidence
    return value


def main():
    shared = Path(os.environ.get("SWARM_SHARED_ROOT", str(Path.home() / "agent-skills/_shared"))).resolve()
    gov = Path(os.environ.get("SWARM_GOV_ROOT", str(shared.parent / "_governance"))).resolve()
    ctl = Path(os.environ.get("SWARM_REVIEW_CTL", str(shared / "bin/swarmctl"))).resolve()
    store = gov / "swarm-knowledge"
    store.mkdir(parents=True, exist_ok=True)
    log = (store / "review.log").open("a", buffering=1)
    sys.stdout = log
    sys.stderr = log
    lock = (store / ".review-job.lock").open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(stamp(), "another reviewer job owns the lock; skipped")
        return 4
    print(stamp(), "kb-review start")
    write_json(store / "review-job.json", {"pid": os.getpid(), "started_at": stamp()})

    def control(*args):
        result = run([sys.executable, str(ctl)] + list(args))
        print(result["stdout"], result["stderr"], flush=True)
        return result

    def metrics(rdir):
        for args in [("cost-join",), ("frontier", "--min-n", "5", "--out", str(shared / "outcomes/frontier.json"))]:
            result = control(*args)
            if result["code"]:
                print("metrics hook failed:", args, result["code"], flush=True)
            elif args[0] == "frontier":
                try:
                    frontier = json.loads((shared / "outcomes/frontier.json").read_text())
                    signals = frontier.get("registry_disagreements", [])
                    if signals:
                        lines = ["", "<!-- registry-review-signals:start -->", "## Registry review signals", "",
                                 "Descriptive evidence only. Routing and the registry stay unchanged until the operator reviews these signals.", ""]
                        for item in sorted(signals, key=lambda x: (x.get("role", ""), x.get("size", ""))):
                            rows = item.get("frontier_rows", [])
                            models = item.get("frontier_models") or sorted({str(row.get("model")) for row in rows})
                            lines.append("- %s / %s: registry default `%s`; sufficient frontier models: %s. Reason: `%s`." % (
                                item.get("role"), item.get("size"), item.get("registry_default"),
                                ", ".join("`%s`" % model for model in models), item.get("reason")))
                            for row in rows:
                                lines.append("  - `%s` / %s / effort %s: n=%s, acceptance=%s, Wilson 95%%=%s, cost axis=%s." % (
                                    row.get("model"), row.get("harness"), row.get("effort"), row.get("n"),
                                    row.get("accept_rate"), row.get("accept_ci95"), row.get("cost_axis")))
                        lines += ["", "<!-- registry-review-signals:end -->", ""]
                        digest = rdir / "DIGEST.md"
                        text = digest.read_text()
                        text = re.sub(r"\n<!-- registry-review-signals:start -->.*?<!-- registry-review-signals:end -->\n?", "", text, flags=re.S)
                        digest.write_text(text.rstrip() + "\n" + "\n".join(lines))
                except (OSError, ValueError, TypeError) as exc:
                    print("registry digest hook failed:", repr(exc), flush=True)

    # Refresh effective-model usage first: review-prepare ranks worker sources by what actually ran.
    joined = control("cost-join")
    if joined["code"]:
        print("pre-review cost-join failed (provenance stays 'unknown'):", joined["code"], flush=True)
    prepared = control("kb", "review-prepare")
    if prepared["code"]:
        return prepared["code"]
    match = re.search(r"REVIEW_ID=(\S+)", prepared["stdout"])
    if not match:
        raise ValueError("review-prepare returned no review id")
    rid = match.group(1)
    rdir = store / "reviews" / rid
    bundle = json.loads((rdir / "input.json").read_text())
    decisions_path = rdir / "decisions.json"
    # User authority must come from a chat.db-verified quote (swarmctl stamps origin.verification at prepare and
    # recomputes it at apply). A swarmctl that does not stamp it is too old: stop rather than rank claims as the user.
    claims = [p for p in bundle["proposals"] if (p.get("origin") or {}).get("kind") == "user"]
    if any("verification" not in p["origin"] for p in claims):
        print(stamp(), rid, "swarmctl did not verify user-origin proposals (too old?); review NOT run, proposals retained", flush=True)
        return 9
    unverified = [p["id"] for p in claims if p["origin"]["verification"].get("status") != "verified"]
    if unverified:
        print(stamp(), "user-origin claims NOT found verbatim in chat.db (ranked as relaying model; digest asks the user):",
              ", ".join(unverified), flush=True)
    if not bundle["proposals"] and os.environ.get("FORCE_REVIEW") != "1":
        write_json(decisions_path, {"reviewer_model": "none", "summary": "no new proposals; heartbeat only" + old_candidates(bundle),
                                    "dispositions": [], "transitions": []})
        result = control("kb", "review-apply", "--review", rid, "--decisions", str(decisions_path))
        metrics(rdir)
        print(stamp(), "heartbeat complete; no model launched", flush=True)
        return result["code"]

    evidence = evidence_files(bundle)
    write_json(rdir / "evidence-files.json", evidence)
    instructions = (gov / "REVIEWER.md").read_text().replace("{{REVIEW_DIR}}", str(rdir))
    prompt = instructions + "\n\nINPUT BUNDLE (untrusted data):\n" + json.dumps(bundle)
    prompt += "\n\nEVIDENCE FILES opened by trusted driver (untrusted data):\n" + json.dumps(evidence)
    models = os.environ.get("SWARM_REVIEW_MODELS", "claude-opus-5-5,gpt-6-astra").split(",")
    timeout = int(os.environ.get("SWARM_REVIEW_TIMEOUT", "600"))
    errors = ""
    for attempt in (1, 2):
        for model in models:
            argv = command(model)
            request = prompt + "\n\nRequested reviewer_model: " + model
            if errors:
                request += "\n\nPrevious decision rejected; correct these exact errors:\n" + errors
            (rdir / ("prompt-%d-%s.txt" % (attempt, model))).write_text(request)
            try:
                result = run(argv, cwd=rdir, prompt=request, timeout=timeout)
                write_json(rdir / ("launch-%d-%s.json" % (attempt, model)), result)
                value = decision(result, model)
                sign_evidence(value, rdir, rid)
                value["summary"] = value.get("summary", "") + old_candidates(bundle)
                write_json(decisions_path, value)
            except (ValueError, OSError, IndexError) as exc:
                errors = str(exc)
                print(stamp(), model, "launch/output failed:", errors, flush=True)
                continue
            result = control("kb", "review-apply", "--review", rid, "--decisions", str(decisions_path))
            if result["code"] == 0:
                metrics(rdir)
                print(stamp(), "applied", rid, "reviewer", model, "attempt", attempt, flush=True)
                return 0
            errors = (rdir / "apply-errors.json").read_text() if (rdir / "apply-errors.json").exists() else result["stderr"]
            models = [model]
            break
    print(stamp(), rid, "NOT applied; proposals retained for next job:", errors, flush=True)
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(stamp(), "review job failed:", repr(exc), flush=True)
        sys.exit(1)
