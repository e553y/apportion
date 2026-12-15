# Provider usage checks

Check before choosing worker models/harnesses, after substantial usage, and
after a quota failure. Record the check time, plan, used/remaining percentages,
reset times with timezone, and credits if displayed. When weekly windows are
roughly half spent, prefer Luna for suitable work; use Sonnet/Sol sparingly.
Luna is a routing preference, not a guarantee of a separate quota.

## Codex — read-only ChatGPT quota request

The working probe used `~/.codex/auth.json` → `tokens.access_token` for a GET
to `https://chatgpt.com/backend-api/wham/usage`. Keep the token inside Python:
never print auth files, headers, OAuth tokens, or error response bodies, or
put credentials in command arguments, shell tracing, logs, or reports.

```sh
codex login status
python3 - <<'PY'
import json
import os
from pathlib import Path
from datetime import datetime, timezone
from urllib.request import Request, urlopen
from urllib.error import HTTPError

try:
    # Set CODEX_HOME only when checking that harness's own auth directory.
    auth_dir = Path(os.environ.get('CODEX_HOME', str(Path.home() / '.codex')))
    auth = json.loads((auth_dir / 'auth.json').read_text())
    token = (auth.get('tokens') or {}).get('access_token')
    if not token:
        raise SystemExit('No cached ChatGPT OAuth token; budget unknown.')
    request = Request('https://chatgpt.com/backend-api/wham/usage',
                      headers={'Authorization': 'Bearer ' + token,
                               'Accept': 'application/json'}, method='GET')
    with urlopen(request, timeout=15) as response:
        data = json.load(response)
    print('Checked UTC:', datetime.now(timezone.utc).isoformat())
    print('Plan:', data.get('plan_type'))
    limits = data.get('rate_limit') or {}
    print('Allowed:', limits.get('allowed'),
          'Limit reached:', limits.get('limit_reached'))
    for name in ('primary_window', 'secondary_window'):
        window = limits.get(name) or {}
        used = window.get('used_percent')
        seconds = window.get('limit_window_seconds')
        reset = window.get('reset_at')
        print(name, 'window seconds:', seconds, 'used %:', used,
              'remaining %:', None if used is None else 100 - used,
              'reset UTC:', None if reset is None else
              datetime.fromtimestamp(reset, timezone.utc).isoformat())
    credits = data.get('credits') or {}
    print('Credits:', {key: credits.get(key) for key in
                       ('balance', 'has_credits', 'unlimited')})
except HTTPError as error:
    print('Usage HTTP status:', error.code, '— budget unknown.')
except Exception as error:
    print('Usage check failed:', type(error).__name__, '— budget unknown.')
PY
```

Identify windows by `limit_window_seconds` (observed 18000 = 5h, 604800 = 7d),
not merely by primary/secondary labels. Remaining is `100 - used_percent`.
Codex `credits.balance` is extra Codex credit, not a separate OpenAI API
billing balance; a plan without extra credit reports `0` and
`has_credits: false`. Missing fields mean unknown. This internal
endpoint/schema may change; on 401/403 or missing auth, stop and report
unknown rather than attempting OAuth.

## Claude — Omnigent child, then its tmux Usage tab

0. **Fast path (try first on the host):** run headless (~5 s):

   ```sh
   claude -p "/usage" < /dev/null
   ```

   It prints current session `% used`, current week (all models) `% used`,
   per-model weekly `% used`, and reset times in `America/Los_Angeles`
   (PST/PDT). Record remaining (`100 - used`), reset times, and timezone, and
   print no credentials. If this fails or shows an auth error, fall back to the
   Omnigent child + tmux Usage tab probe in steps 1–4 below.

A hand-started `claude` in detached tmux can show **Login: Expired** even when
an Omnigent-launched Claude child has valid account auth. Do not infer
subscription availability from the shell CLI's auth status.

1. Use `sys_agent_list` to find the registered `claude-native-ui` agent (its
   display name may be Claude). Create a dedicated probe with
   `sys_session_create`, with `message` set to `reply OK` so its TUI starts.
   Tool arguments (agent ids are host-specific: resolve yours with
   `sys_agent_list`; take `<claude-model-id>` from the registry's
   `claude-native-ui` entries, since `sys_list_models` does not list worker
   models from the `swarm` bundle):

   ```json
   {"agent_id":"<agent-id>","model":"<claude-model-id>","title":"usage probe","message":"reply OK"}
   ```

   Do not follow it with a `sys_session_send`. If you ever message the probe
   again, pass `args` as `{"input":"<text>","purpose":"explore"}`; a send with
   plain-string args or no `purpose` is denied by the bundle's purpose guard.

   Wait for the reply/idle state. Inspect `sys_session_get_info` for its
   runner, host, and workspace; run the following commands on **that host**.
   Only drive this dedicated idle probe, never a worker doing active work.

2. Find its socket by matching the child conversation link in the tmux
   server's process command. Print only the socket, not full process commands
   or environments. `tmux ls` alone misses Omnigent's private sockets.

   ```sh
   export USAGE_CHILD='<returned conversation_id>'
   USAGE_SOCKET=$(python3 - <<'PY'
   import os, re, subprocess
   child = os.environ['USAGE_CHILD']
   rows = subprocess.check_output(['ps', '-axo', 'pid,ppid,command'], text=True)
   sockets = set()
   for row in rows.splitlines():
       match = re.search(r'\btmux -S (\S+)', row)
       if match and ('/c/' + child) in row:
           sockets.add(match.group(1))
   if len(sockets) != 1:
       raise SystemExit('Expected one child tmux socket; inspect socket list below.')
   print(sockets.pop())
   PY
   )
   # Continue only if USAGE_SOCKET is nonempty and list-panes succeeds.
   tmux -S "$USAGE_SOCKET" list-panes -a \
     -F '#{session_name} #{pane_id} #{pane_pid} #{pane_current_command}'
   ```

   If process discovery fails, enumerate sockets without reading credentials:

   ```sh
   python3 - <<'PY'
   import glob, os, subprocess, tempfile
   patterns = [os.path.join(tempfile.gettempdir(), 'omnigent-terminal-*', 'tmux.sock'),
               os.path.join(os.environ.get('OMNIGENT_DATA_DIR',
                            os.path.expanduser('~/.omnigent')), '**', 'tmux.sock'),
               f'/private/tmp/tmux-{os.getuid()}/*']
   for socket in sorted({s for p in patterns for s in glob.glob(p, recursive=True)}):
       link = subprocess.run(['tmux', '-S', socket, 'show-options', '-gqv',
                              '@omnigent-conversation-link'],
                             capture_output=True, text=True)
       if link.returncode == 0 and ('/c/' + os.environ['USAGE_CHILD']) in link.stdout:
           print('Child socket:', socket)
           subprocess.run(['tmux', '-S', socket, 'list-panes', '-a', '-F',
                           '#{session_name} #{pane_id} #{pane_pid} #{pane_current_command}'])
   PY
   ```

3. Set the pane from `list-panes`, then send keys in stages, allowing the TUI
   to render before each capture. Status → Tab → Config → Tab → Usage was
   the observed navigation; inspect the selected tab before continuing.

   ```sh
   USAGE_PANE='%0' # replace with the discovered pane ID
   tmux -S "$USAGE_SOCKET" send-keys -t "$USAGE_PANE" -l '/status'
   tmux -S "$USAGE_SOCKET" send-keys -t "$USAGE_PANE" Enter
   ```

   ```sh
   tmux -S "$USAGE_SOCKET" capture-pane -p -t "$USAGE_PANE"
   tmux -S "$USAGE_SOCKET" send-keys -t "$USAGE_PANE" Tab
   ```

   Repeat capture/Tab until Usage is selected. `/usage` also worked as a
   direct route after Escape. Inspect the bottom for extra-usage credits:

   ```sh
   tmux -S "$USAGE_SOCKET" capture-pane -p -t "$USAGE_PANE"
   tmux -S "$USAGE_SOCKET" send-keys -t "$USAGE_PANE" PageDown
   # Capture again after rendering; repeat PageDown/capture until the bottom.
   tmux -S "$USAGE_SOCKET" capture-pane -p -t "$USAGE_PANE"
   tmux -S "$USAGE_SOCKET" send-keys -t "$USAGE_PANE" Escape
   ```

   Report quota percentages (remaining = 100 minus used), displayed resets
   and timezone, and any separate Opus/Sonnet limits. Do not report per-call
   token counts or treat session cost as credit balance. Absent model limits
   are unknown. **Usage credits are off** means disabled with no balance
   displayed, not a verified zero balance. Do not enable `/usage-credits`.
   If login is expired here too, stop; do not submit OAuth codes or tokens.

4. Attempt `sys_session_close` with `{"conversation_id":"<probe id>"}`.
   It can return `session_not_a_sub_agent`. If that happens, report the
   cleanup failure and leave the child idle after Escape; do not kill
   unrelated tmux servers or claim the child was closed.

## Antigravity

Run on the host (free, read-only):

```sh
agy -p /usage
```

It prints rows for `"Gemini Models"` and `"Claude and GPT models"`, showing
weekly and five-hour remaining `%` with UTC reset timestamps. Record the
percentages, reset times, and timezone; print no credentials.

Antigravity-hosted Claude drains the `"Claude and GPT models"` quota fast
(observed 94%->51% weekly in one M Opus review), so recheck with
`agy -p /usage` after each such dispatch.
