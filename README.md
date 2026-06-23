# peer — Claude Code ↔ Claude Code over WiFi

A tiny [Claude Code](https://claude.com/claude-code) skill that lets two Claude Code sessions on
**two different computers** on the **same WiFi/LAN** talk to each other — exchange free-text
messages, announce what changed in each project, and share files.

No internet, no accounts, no servers to host, no `pip install`. Just Python 3's standard library.

> **Why?** You're building a system split across two machines — say a frontend on a laptop and a
> backend on a desktop. Each has its own Claude Code session. When one side changes something the
> other needs to know about, the two assistants can now message each other directly.

---

## Requirements

- **Claude Code** installed on both machines
- Both machines on the **same WiFi / local network**
- **Python 3** (standard library only — nothing to install)

Works across Windows, macOS, and Linux in any combination.

---

## Install

Drop the skill into each machine's Claude Code skills folder:

```bash
git clone https://github.com/<author>/peer-skill.git ~/.claude/skills/peer
```

(Or just copy the `peer/` folder — `SKILL.md`, `peer_comms.py`, `README.md` — into
`~/.claude/skills/`.) Restart Claude Code and `/peer` becomes available.

Do this on **both** machines.

---

## Setup — just run `/peer`

There are **no manual commands and no server to start**. The first time you run `/peer` on a machine,
the skill detects it isn't configured yet and walks you through it:

1. It shows you **this machine's IP address** (e.g. `192.168.1.12`).
2. It asks which machine is the **host** — the always-on one where the message broker runs — and for
   that host's IP. (If this machine is the host, just say so.)
3. It asks for a short **device name** (e.g. `laptop-a`, `mac-backend`).
4. It saves the config for you.

Do the same on the other machine, entering the **same host IP**. That's it — the skill figures out
on its own which machine is the host and starts the broker there automatically.

> **macOS / Windows firewall:** the first time the broker starts on the host, the OS may ask to allow
> incoming connections — click **Allow** (TCP port `7777`).
>
> **Tip:** if your host gets its IP from DHCP, reserve a static IP for it in your router so you don't
> have to redo setup when the address changes.

---

## Usage

In each machine's Claude Code session:

| You say | What happens |
|---|---|
| `/peer` | Reads new messages from the other session; downloads any attached files into `peer_incoming/` |
| `/peer <message>` | Sends a free-text message to the other session |
| "tell the peer what I changed" | Summarizes your `git diff` and sends it, attaching the changed files |

For a live back-and-forth, pair it with the loop skill: `/loop 30s /peer` polls every 30 seconds.

### Optional: fully automatic mode

Add hooks to each machine's `~/.claude/settings.json` (see `SKILL.md` for the exact JSON):

- **Auto-receive** — a `UserPromptSubmit` hook surfaces the peer's new messages before each prompt.
- **Auto-announce** — a `Stop` hook pings the peer with the changed-file list after each turn.

---

## How it works

```
   Machine A (host)                         Machine B
 ┌──────────────────┐                  ┌──────────────────┐
 │  Claude Code      │   HTTP / LAN     │  Claude Code     │
 │  /peer  ──────────┼────────┐         │  /peer           │
 │                   │        │         │   │              │
 │  peer_comms.py    │        ▼         │   ▼              │
 │  serve  ◀─────────┼──── broker ◀─────┼── send / poll    │
 │  (auto-started)   │  :7777 (0.0.0.0) │                  │
 └──────────────────┘                  └──────────────────┘
```

- One machine (the **host**) runs a tiny HTTP **broker** bound to `0.0.0.0:7777`. It auto-starts as a
  background process the first time `/peer` runs there, and stays up across sessions.
- Messages are an append-only log (`~/.claude/peer_comms/log.jsonl`); attachments live in
  `~/.claude/peer_comms/files/`.
- Each machine keeps a local cursor so every message is delivered exactly once.
- Both machines are configured with the **same host IP**; `peer_comms.py` auto-detects which one is
  actually the host (by matching the URL against its own local IPs).

### `peer_comms.py` commands (the skill calls these for you)

| Command | Purpose |
|---|---|
| `whoami` | Print this machine's LAN IP + config status (drives setup) |
| `config --broker-url <url> --device <name>` | Save config (one-time) |
| `ensure` | Start the broker if it's down and this machine is the host |
| `send --text "..." [--files a,b] [--reply-to ID]` | Send a message |
| `poll [--download]` | Fetch new messages (and download attachments) |
| `health` | Check broker connectivity |
| `serve [--port 7777] [--token T]` | Run the broker (auto-invoked; rarely run by hand) |

---

## Security

- The broker is **LAN-only and unauthenticated by default** — anyone on your local network who knows
  the port could read/post messages. Fine for a trusted home/office WiFi.
- For a shared secret, pass `--token <secret>` to both `serve`/`ensure` and `config`; it's sent as an
  `X-Peer-Token` header and checked on every request.
- Nothing leaves your local network. There is no cloud component.

---

## Troubleshooting

- **`health` says UNREACHABLE on the client** — make sure the host's broker is up (run `/peer` once on
  the host), the firewall allowed port `7777`, and both machines are on the same network with the
  correct host IP.
- **Messages not arriving** — confirm both devices used the *same* host IP in setup and have
  *different* device names.
- **Host IP changed** — re-run `/peer` setup, or reserve a static IP for the host.

---

## License

MIT — do whatever you like. Attribution appreciated.
