---
name: peer
description: Talk to a Claude Code session on another machine over the same WiFi. Send/receive free-text messages, announce what changed in the current project, and share files via a tiny local broker. Use when two devices (e.g. Windows frontend + Mac backend) are working on linked projects and need to stay in sync.
---

Two Claude Code sessions on the **same WiFi** exchange messages and files through a small
broker (`peer_comms.py` in this skill folder). No internet, no accounts, no cable.

`SCRIPT` below = the full path to `peer_comms.py` in this skill's directory. On Windows run it
with `python "<SCRIPT>" ...`; on macOS use `python3 "<SCRIPT>" ...`.

## Autonomous first-run setup

Every time `/peer` runs, FIRST check whether this machine is configured:

```
python "<SCRIPT>" whoami
```

- If it prints `configured: yes` → setup is done. Skip to **Using `/peer`** below.
- If it prints `configured: no` → walk the user through setup right now (do not make them run
  commands by hand — you run them):

1. Read `device_ip` from the `whoami` output and **tell the user this machine's IP**, e.g.
   "Bu qurilmaning IP manzili: `192.168.1.12`."
2. Ask the user two things (in their language):
   - **"Qaysi qurilma HOST? (doim yoniq turadigan, broker ishlайdigan mashina) — uning IP'sini ayting."**
     If the user says THIS machine is the host, use this machine's `device_ip` as the host IP.
   - **A short device name** for this machine (suggest one from its role, e.g. `laptop-a`,
     `mac-backend`, `win-frontend`). Accept whatever they give.
3. Save the config yourself — **both machines use the SAME host IP**; the script auto-detects which
   one is actually the host:
   ```
   python "<SCRIPT>" config --broker-url http://<HOST_IP>:7777 --device <name>
   ```
4. Confirm it worked: `python "<SCRIPT>" whoami` again → should now say `configured: yes` and show
   `is_host: yes/no`.
5. **Tell the user to repeat `/peer` on the OTHER machine** and, when it asks for the host IP, enter
   the **same** host IP. (On the other machine you'll do steps 1–4 for them.)

That's the whole setup — one host IP entered on each machine, saved automatically. No manual server
start: the broker auto-starts on the host the first time `/peer` runs there. On macOS the firewall
may prompt once → the user clicks **Allow** (TCP 7777).

Tip: if the host's IP can change (DHCP), suggest the user give it a static/reserved IP in the router
so they don't have to re-run setup.

## Using `/peer`

**`/peer` (no extra words) → check for messages.** Run:
`python "<SCRIPT>" poll --download`
- Output empty = nothing new (say so briefly).
- Otherwise summarize each peer message to the user in their language. Downloaded attachments land
  in `./peer_incoming/` — mention the paths and read them if relevant. If a message asks a question
  or implies action, offer to reply or to act.

**`/peer <message>` → send that text to the peer.** Run:
`python "<SCRIPT>" send --text "<message>"`
To reply to a specific message, add `--reply-to <id>`.

**"Tell the peer what I changed" / sharing changes.** In the current project:
1. Get changed files: `git status --porcelain` and/or `git diff --name-only`.
2. Write a short (1–2 sentence) human summary of what changed and why it matters to the other side
   (e.g. "backend embedding dim is now 1024, frontend must update the vector length").
3. Send it, attaching the relevant changed files when useful:
   `python "<SCRIPT>" send --text "<summary>" --files path1,path2`
   (Comma-separated paths, no spaces around commas. Omit `--files` for text-only.)

Keep the conversation rich and natural — these are two Claude sessions collaborating, so include
context, decisions, and questions, not just file names.

## Near-real-time back-and-forth

For a live conversation, pair with the loop skill so messages are pulled on an interval, e.g.
`/loop 30s /peer` — each tick polls and surfaces anything new. Stop the loop to end the session.

## Optional: automatic mode (hooks)

These make sync hands-free. Add to **each machine's** `~/.claude/settings.json` (only after the user
confirms). Use `python` on Windows, `python3` on macOS, and the absolute `<SCRIPT>` path.

- **Auto-receive** — peer messages appear before each prompt (`poll` stdout is injected as context):
  ```json
  {
    "hooks": {
      "UserPromptSubmit": [
        { "hooks": [ { "type": "command", "command": "python \"<SCRIPT>\" poll --download" } ] }
      ]
    }
  }
  ```
- **Auto-announce** — after a turn that changed files, ping the peer with the file list. Create a
  small wrapper (e.g. `peer_announce.sh`/`.cmd`) that runs `git diff --name-only`, and if non-empty
  calls `... send --text "turn done; changed: <files>"`; exit silently when there are no changes so
  it never spams. Wire it as a `Stop` hook. Rich, written summaries still come from manual `/peer`,
  since a shell hook can't author prose.

Auto-receive + manual `/peer` for sending is the lightest useful combo if unsure.

- **Host pre-warm (optional)** — on the host machine, a `SessionStart` hook running
  `python3 "<SCRIPT>" ensure` brings the broker up the moment Claude Code opens, so the other
  machine can reach it even before the host does anything. (Not required — any `send`/`poll` on the
  host also auto-starts it.)

## Notes

- The broker auto-starts on the host as a detached background process and keeps running across
  sessions (it logs to `~/.claude/peer_comms/broker.log`). `ensure` starts it on demand; running
  `serve` twice is safe — it detects the running one and exits. To stop it, kill the `serve` process.
- The broker stores messages in `~/.claude/peer_comms/log.jsonl` and files in `.../files/` on the
  host. A per-machine cursor (`~/.claude/peer_comms_cursor`) ensures each message is shown once.
- LAN-only and unauthenticated by default. For a shared secret, pass `--token <t>` to both `serve`
  and `config`.
- The script is pure Python stdlib — copy this whole `peer` folder to the other machine's
  `~/.claude/skills/` so both sides have it.
