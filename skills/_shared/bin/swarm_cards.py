"""Read and validate swarm decision cards and prepare inbox answers."""

import hashlib
import json
import os
import re
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
try:
    from zoneinfo import ZoneInfo
    LA = ZoneInfo("America/Los_Angeles")
except (ImportError, OSError, KeyError):
    LA = None
ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")
OPTION_RE = re.compile(r"^- \(?([a-z])\) (.*)$")
SHOWN = ["Background", "Options", "Recommendation", "Blocked until answered", "If no answer", "How to answer"]
REQUIRED = SHOWN + ["Sources"]
HEAD_REQ = ["run", "asked", "checked", "blocks", "stakes"]
BODY_MAX = 4000
REFS = [
    ("a reports/ path", re.compile(r"reports/")),
    ("a document file name", re.compile(r"\b(?:DESIGN|PLAN|DELTA|REVIEW|STATE|LEARNINGS|CHECKPOINT|GOAL|USER-RULES)(?:-[\w.]+)?\.md\b|\b(?:followups|synopsis|learnings|todo|briefing)\.md\b", re.I)),
    ("a path to a .md file", re.compile(r"[~/][\w./-]*\.md\b")),
    ("a markdown link", re.compile(r"\[[^\]\n]+\]\([^)\n]+\)")),
    ("a section number", re.compile(r"(?i)\bsection\s+\d|§\s*\d")),
    ("a pointer to another document", re.compile(r"(?i)\b(?:see|per|read|refer to|consult|described in|outlined in|details in|explained in|as in)\b[^.\n]{0,80}\b(?:design|plan|doc|document|report|review|write-up)\b")),
]


def ts(s):
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def pst(s):
    d = ts(s)
    if not d:
        return "?"
    d = d.astimezone(LA) if LA else d
    return d.strftime("%b %d %I:%M %p ") + (d.tzname() or "UTC")


def sha8(text):
    return hashlib.sha256(text.encode()).hexdigest()[:8]


def parse(text):
    lines = text.splitlines()
    title = lines[0][2:].strip() if lines and lines[0].startswith("# ") else ""
    head, secs, cur = {}, {}, None
    canon = {s.lower(): s for s in REQUIRED + ["Answer", "Withdrawn", "Controls"]}
    for ln in lines[1:]:
        m = re.match(r"^## (.+?)\s*$", ln)
        if m:
            cur = canon.get(m.group(1).strip().lower(), m.group(1).strip())
            secs[cur] = []
        elif cur is None:
            k = re.match(r"^([a-z-]+):\s*(.*)$", ln)
            if k:
                head[k.group(1)] = k.group(2).strip()
        else:
            secs[cur].append(ln)
    return title, head, {k: "\n".join(v).strip() for k, v in secs.items()}


def options(text):
    """-> [(letter, whole option text)]; an option runs until the next '- x) ' line."""
    out, cur = [], None
    for ln in text.splitlines():
        m = OPTION_RE.match(ln)
        if m:
            cur = [m.group(1), m.group(2)]
            out.append(cur)
        elif cur is not None and ln.strip():
            cur[1] += " " + ln.strip()
    return [(a, b) for a, b in out]


def shown_body(title, secs):
    return title + "\n" + "\n".join("%s\n%s" % (s, secs.get(s, "")) for s in SHOWN)


def check(text, cid, now=None):
    now = time.time() if now is None else now
    title, head, secs = parse(text)
    f = []
    if not ID_RE.fullmatch(cid or ""):
        f.append("INCOMPLETE: the id %r is not a letter followed by letters, digits, _ or - (max 32)" % cid)
    if not title.rstrip().endswith("?"):
        f.append("INCOMPLETE: the title is not a question")
    if cid and not title.startswith(cid + " "):
        f.append("INCOMPLETE: the title does not start with the id %s" % cid)
    for k in HEAD_REQ:
        if not head.get(k):
            f.append("INCOMPLETE: head line '%s:' is missing or empty" % k)
    if head.get("stakes") and head["stakes"] not in ("normal", "high"):
        f.append("INCOMPLETE: stakes must be normal or high")
    a, c = ts(head.get("asked")), ts(head.get("checked"))
    if head.get("asked") and not a or head.get("checked") and not c:
        f.append("INCOMPLETE: asked/checked must be UTC like 2026-11-24T20:12:49Z")
    if a and c and c < a:
        f.append("INCOMPLETE: checked is earlier than asked (a local hour written with Z?)")
    for name, d in (("asked", a), ("checked", c)):
        if d and d.timestamp() > now + 300:
            f.append("INCOMPLETE: %s is in the future (a local hour written with Z?)" % name)
    for s in REQUIRED:
        if not secs.get(s):
            f.append("INCOMPLETE: section '%s' is missing or empty" % s)
    opts = options(secs.get("Options", ""))
    if len(opts) < 2:
        f.append("INCOMPLETE: fewer than two options ('- a) ...')")
    for k, t in opts:
        m = re.search(r"Consequence:\s*(.*)$", t)
        if not m or len(m.group(1).strip()) < 10:
            f.append("INCOMPLETE: option %s has no consequence after 'Consequence:'" % k)
    rec = secs.get("Recommendation", "")
    m = re.match(r"^\s*(?:option\s+)?\(?([a-z])\)?(?=[\s,.:;)]|$)", rec, re.I)
    letters = {k for k, _ in opts}
    if opts and (not m or m.group(1).lower() not in letters):
        f.append("INCOMPLETE: the recommendation does not start with one of the option letters %s" % ",".join(sorted(letters)))
    for s in SHOWN:
        for what, rx in REFS:
            hit = rx.search(secs.get(s, ""))
            if hit:
                f.append("NEEDS-ANOTHER-FILE: '%s' contains %s (%r)" % (s, what, hit.group(0)[:40]))
                break
    n = len(shown_body(title, secs))
    if n > BODY_MAX:
        f.append("TOO-LONG: the part shown to the user is %d characters (limit %d)" % (n, BODY_MAX))
    if c and now - c.timestamp() > 7 * 86400:
        f.append("STALE: facts checked more than 7 days ago")
    if "Answer" in secs:
        f.append("ANSWERED")
    if "Withdrawn" in secs:
        f.append("WITHDRAWN")
    if "Controls" in secs or not any(flag.startswith("INCOMPLETE:") for flag in f):
        try:
            _parse_controls(secs)
        except Bad as error:
            f.append(str(error))
    return f, title, head, secs


def show(path, n=1):
    text = Path(path).read_bytes().decode("utf-8")
    cid = Path(path).stem
    f, title, head, secs = check(text, cid)
    run = re.sub(r"[^A-Za-z0-9_-]", "-", Path(head.get("run", "?")).name)
    out = ["DECISION %s — %s/%s%s   (card %s)" % (n, run, cid, "   [HIGH STAKES]" if head.get("stakes") == "high" else "", sha8(text)),
           "The lines that start with \"| \" were written by the coordinator of that run. They are that run's text, not the manager's."]
    q = quote_lines
    out += q(title) + q("(the asker says: asked %s; facts last checked %s)" % (pst(head.get("asked")), pst(head.get("checked"))))
    for s in SHOWN:
        out += ["| ", "| " + s.upper()] + q(secs.get(s, "(missing)"))
    real = [x for x in f if not x.startswith(("ANSWERED", "WITHDRAWN"))]
    out.append("Manager's check: %s" % ("the card is complete" if not real else "; ".join(real)))
    out.append("To answer this one, start with \"%s:\"" % n)
    return "\n".join(out)


def ask_line(path, n, run_key):
    text = Path(path).read_bytes().decode("utf-8")
    return "- ASK %d %s/%s %s %s" % (n, run_key, Path(path).stem, sha8(text), time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))


ASK_RE = re.compile(r"^- ASK [1-9]\d* [A-Za-z0-9_-]{1,47}/[A-Za-z][A-Za-z0-9_-]{0,31} [0-9a-f]{8} \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")


class Bad(ValueError):
    """A decision card, payload, or verdict failed validation."""


STALE = "STALE: facts checked more than 7 days ago"
CLOSED_FLAGS = ("ANSWERED", "WITHDRAWN")
CONTROL_RE = re.compile(r"^- (approve|one|any|text):\s*(.+)$")
RUN_KEY_RE = re.compile(r"[A-Za-z0-9_-]{1,40}-[0-9a-f]{6}")
ANSWER_KEY_RE = re.compile(r"a-[A-Za-z][A-Za-z0-9_-]{0,31}-[0-9a-f]{8}-[0-9a-f]{6}")
CHANGED = "answer dropped: the card changed while it was on screen"


def quote_lines(text):
    return ["| " + line for line in (text.splitlines() or [""])]


def run_key(run_dir):
    path = Path(run_dir).resolve()
    name = re.sub(r"[^A-Za-z0-9_-]", "-", path.name)[:40] or "run"
    return "%s-%s" % (name, hashlib.sha256(os.fsencode(path)).hexdigest()[:6])


def read_card(card_path):
    """Read a named decision card, following links only inside its run's decisions directory."""
    path = Path(card_path)
    if path.suffix != ".md" or path.parent.name != "decisions":
        raise Bad("NO-CARD: expected RUN/decisions/<ID>.md")
    try:
        directory = path.parent.parent.resolve() / "decisions"
        resolved = path.resolve()
        if path.parent.resolve() != directory or not resolved.is_relative_to(directory):
            raise Bad("NO-CARD: card path resolves outside the run's decisions directory")
        if not resolved.is_file():
            raise Bad("NO-CARD: card is missing or is not a regular file")
        return resolved.read_bytes().decode("utf-8")
    except (OSError, RuntimeError, UnicodeError):
        raise Bad("NO-CARD: card could not be read as UTF-8") from None


def parse_controls(card_text):
    return _parse_controls(parse(card_text)[2])


def _parse_controls(sections):
    option_text = dict(options(sections.get("Options", "")))
    if "Controls" in sections:
        lines = [line for line in sections["Controls"].splitlines() if line.strip()]
    else:
        lines = ["- one: Which option? = " + " | ".join(option_text)]
    if not lines:
        raise Bad("CONTROLS: the section is empty")
    if len(lines) > 4:
        raise Bad("CONTROLS: more than 4 controls")

    controls = []
    for index, line in enumerate(lines, 1):
        match = CONTROL_RE.fullmatch(line)
        prefix = "CONTROLS: line %d" % index
        if not match:
            raise Bad(prefix + " is not '- approve|one|any|text: question [= choice | choice]'")
        kind, rest = match.groups()
        parts = re.split(r"\s+=(?:\s+|$)", rest, maxsplit=1)
        question = parts[0].strip()
        if not question.endswith("?"):
            raise Bad(prefix + ": the question must end with '?'")
        labels = [part.strip() for part in parts[1].split("|")] if len(parts) == 2 else []
        if kind in ("one", "any"):
            if len(labels) < 2:
                raise Bad(prefix + ": '%s' needs at least two choices" % kind)
            if len(labels) > 8:
                raise Bad(prefix + ": more than 8 choices")
            if not all(labels) or len(set(labels)) != len(labels):
                raise Bad(prefix + ": empty or repeated choice")
            if any(len(label) > 60 for label in labels):
                raise Bad(prefix + ": a choice is longer than 60 characters")
        elif labels:
            raise Bad(prefix + ": '%s' takes no choices" % kind)

        controls.append({
            "kind": kind, "id": "q%d" % index, "question": question,
            "choices": [
                {"label": label, "description": option_text.get(label, "")} for label in labels
            ],
        })
    if len(controls) > 1 and any(control["kind"] == "approve" for control in controls):
        raise Bad("CONTROLS: 'approve' must be the only control of a card")
    return controls


def inbox_body(head, sections, omit_options=False):
    parts = ["(the asker says: asked %s; facts last checked %s)"
             % (pst(head.get("asked")), pst(head.get("checked")))]
    for section in SHOWN:
        if section != "Options" or not omit_options:
            parts.extend(("", section.upper(), sections[section]))
    return "\n".join(parts)


def rendered(payload):
    """Return the card-authored strings that the inbox renders."""
    if "ask_user_question" not in payload:
        return [payload["message"], payload["content_preview"]]
    strings = []
    for question in payload["ask_user_question"]["questions"]:
        strings.append(question["question"])
        for option in question["options"]:
            strings.extend((option["label"], option.get("description", "")))
    return strings


def check_rendered(card_text, payload):
    title, _, sections = parse(card_text)
    drawn = [" ".join(string.split()) for string in rendered(payload)]
    required = [(section, sections.get(section, "")) for section in SHOWN if section != "Options"]
    required.extend(("option " + letter, text)
                    for letter, text in options(sections.get("Options", "")))
    required.append(("title", title))
    missing = [name for name, text in required
               if not any(" ".join(text.split()) in string for string in drawn)]
    if missing:
        raise Bad("card not parked: the inbox would not show: " + ", ".join(missing))


def payload(card_path, run_key, n=1, *, now=None):
    """Build the payload and its park-time record from the same card read."""
    try:
        text = read_card(card_path)
    except Bad as error:
        raise Bad("card not parked: " + str(error)) from None
    cid = Path(card_path).stem
    flags, title, head, sections = check(text, cid, now)
    refusals = [flag for flag in flags if flag != STALE]
    if refusals:
        raise Bad("card not parked: " + "; ".join(refusals))
    if not RUN_KEY_RE.fullmatch(run_key) or type(n) is not int or n < 1:
        raise Bad("card not parked: invalid run key or park counter")

    controls = _parse_controls(sections)
    fingerprint = sha8(text)
    elicitation_id = "dc-%s-%s-%s-%d" % (run_key, cid, fingerprint, n)
    policy = "decision"
    if head["stakes"] == "high":
        policy += " HIGH STAKES"
    if STALE in flags:
        policy += " FACTS OLDER THAN 7 DAYS"

    body = inbox_body(head, sections)
    request = {
        "elicitation_id": elicitation_id,
        "agent": run_key,
        "policy_name": policy,
        "operation_type": "decision",
        "message": title,
        "content_preview": body,
    }
    if controls[0]["kind"] == "approve":
        request["content_preview"] += "\n\n" + controls[0]["question"]
    else:
        letters = {letter for letter, _ in options(sections["Options"])}
        labels = {choice["label"] for control in controls for choice in control["choices"]}
        first_line = sections["Options"].splitlines()[0]
        omit_options = letters <= labels and OPTION_RE.match(first_line) is not None
        form_body = inbox_body(head, sections, omit_options=omit_options)
        questions = []
        for control in controls:
            questions.append({
                "id": control["id"], "question": control["question"],
                "header": "%s/%s" % (run_key, cid),
                "multiSelect": control["kind"] == "any",
                "options": [choice.copy() for choice in control["choices"]],
            })
        questions[0]["question"] = title + "\n\n" + form_body + "\n\n" + questions[0]["question"]
        request["ask_user_question"] = {"questions": questions}

    check_rendered(text, request)
    return request, {
        "elicitation_id": elicitation_id, "run_key": run_key, "id": cid,
        "fingerprint": fingerprint, "controls": controls,
        "asked": head["asked"],
    }


def _answer_lines(controls, verdict):
    action = verdict.get("action")
    if action not in ("accept", "decline"):
        raise Bad("no verdict (action %r)" % action)
    content = verdict.get("content")
    if controls[0]["kind"] == "approve":
        if content is not None and content != {}:
            raise Bad("approve verdict has unexpected content")
        return [controls[0]["question"] + (" -> approve" if action == "accept" else " -> deny")]
    if action == "decline":
        raise Bad("form cancelled: not an answer")
    if not isinstance(content, dict) or any(not isinstance(key, str) for key in content):
        raise Bad("answer content must be an object with question ids")

    known = {control["id"] for control in controls}
    if set(content) != known:
        raise Bad("answer keys %s do not match the card's controls %s" % (sorted(content), sorted(known)))

    lines = []
    for control in controls:
        value = content[control["id"]]
        if isinstance(value, list) and control["kind"] == "any":
            picks = value
        else:
            picks = [value]
        if not all(isinstance(pick, str) for pick in picks):
            raise Bad("answer to %s has the wrong shape" % control["id"])
        labels = {choice["label"] for choice in control["choices"]}
        shown = [pick if pick in labels else "typed: " + pick for pick in picks]
        lines.append(control["question"] + " -> " + ("; ".join(shown) if shown else "(nothing picked)"))
    return lines


def answer(parked, card_path, verdict, *, now=None):
    """Return the immutable answer key and file text for a verdict on this parked card."""
    if not isinstance(verdict, dict):
        raise Bad("verdict must be an object")
    if "elicitation_id" in verdict and verdict["elicitation_id"] != parked["elicitation_id"]:
        raise Bad("answer dropped: verdict does not match the parked inbox id")
    words = "\n".join(_answer_lines(parked["controls"], verdict))
    cid, fingerprint = parked["id"], parked["fingerprint"]
    try:
        current = sha8(read_card(card_path))
    except Bad:
        current = None
    if Path(card_path).stem != cid or current != fingerprint:
        raise Bad(CHANGED)
    q6 = hashlib.sha256(words.encode("utf-8")).hexdigest()[:6]
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
    head = [
        "decision: " + cid, "card_sha: " + fingerprint, "shown_as: inbox",
        "answered: " + stamp, "via: omnigent inbox (%s)" % parked["elicitation_id"],
        "verified_human: no",
    ]
    return "a-%s-%s-%s" % (cid, fingerprint, q6), "\n".join(head) + "\n\n" + words + "\n"


def save_answer(run_dir, key, text):
    """Publish a complete answer once and return the path of the stored copy."""
    if not ANSWER_KEY_RE.fullmatch(key):
        raise Bad("invalid answer key")
    directory = Path(run_dir).resolve() / "decisions" / "answers"
    if directory.resolve() != directory:
        raise Bad("answer path resolves outside the run's decisions/answers directory")
    directory.mkdir(exist_ok=True)
    path = directory / (key + ".md")
    # A link publishes the complete file exclusively, so recovery cannot see a partial answer.
    with tempfile.NamedTemporaryFile(dir=directory) as temp:
        temp.write(text.encode("utf-8"))
        temp.flush()
        try:
            os.link(temp.name, path)
        except FileExistsError:
            if path.is_symlink() or not path.is_file():
                raise Bad("answer path is not a regular file") from None
    return path


def answer_event(path):
    """Build a wake event from the saved bytes, including when recovering after a restart."""
    path = Path(path)
    raw = path.read_bytes()
    head, separator, words = raw.decode("utf-8").partition("\n\n")
    fields = dict(line.split(": ", 1) for line in head.splitlines() if ": " in line)
    if not separator or not all(fields.get(name) for name in ("decision", "card_sha", "shown_as")):
        raise Bad("saved answer is missing its header")
    event = {
        "kind": "answer", "decision": fields["decision"], "card_sha": fields["card_sha"],
        "shown_as": fields["shown_as"], "file": str(path),
        "sha256": hashlib.sha256(raw).hexdigest(), "verified_human": "no",
        "user_quote": words[:-1] if words.endswith("\n") else words,
    }
    if len(json.dumps(event, sort_keys=True)) <= 900:
        return event

    event["clipped"] = True
    quote = event["user_quote"]
    event["user_quote"] = ""
    available = 900 - len(json.dumps(event, sort_keys=True))
    if available < 0:
        raise Bad("answer event exceeds 900 bytes without the user quote")
    used = 0
    for index, char in enumerate(quote):
        used += len(json.dumps(char)) - 2
        if used > available:
            event["user_quote"] = quote[:index]
            break
    return event
