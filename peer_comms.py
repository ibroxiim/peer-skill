#!/usr/bin/env python3
"""peer_comms.py — tiny LAN message broker + client for Claude Code <-> Claude Code chat.

Two Claude Code sessions on the SAME WiFi (no cable needed) use this to exchange
free-text messages and share files. One machine runs `serve` (the broker); both
machines run `config` once, then use `send` / `poll`.

Pure Python standard library only — runs on Windows (`python`) and macOS (`python3`)
with no `pip install`. Project-agnostic: device names and message text are free-form.

Subcommands:
  serve    Run the broker (bind 0.0.0.0:<port>). Run this on ONE machine (the host).
  config   Save this machine's broker URL + device name (one-time).
  send     Send a message to the peer (optionally attach files).
  poll     Fetch new peer messages since the last read (optionally download files).
  health   Check that the broker is reachable.
"""

import argparse
import json
import os
import socket
import subprocess
import sys
import time
import uuid
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# ---------------------------------------------------------------------------
# Paths / config
# ---------------------------------------------------------------------------

CLAUDE_DIR = os.path.join(os.path.expanduser("~"), ".claude")
CONFIG_PATH = os.path.join(CLAUDE_DIR, "peer_comms_config.json")
CURSOR_PATH = os.path.join(CLAUDE_DIR, "peer_comms_cursor")
DEFAULT_STORE = os.path.join(CLAUDE_DIR, "peer_comms")
BROKER_LOG = os.path.join(DEFAULT_STORE, "broker.log")
BROKER_PID = os.path.join(DEFAULT_STORE, "broker.pid")
DEFAULT_PORT = 7777


def load_config():
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        sys.exit(
            "No peer config found. Run first:\n"
            "  python peer_comms.py config --broker-url http://<HOST_IP>:7777 "
            "--device <name>"
        )


def read_cursor():
    try:
        with open(CURSOR_PATH, "r", encoding="utf-8") as f:
            return int(f.read().strip() or "0")
    except (FileNotFoundError, ValueError):
        return 0


def write_cursor(value):
    os.makedirs(CLAUDE_DIR, exist_ok=True)
    with open(CURSOR_PATH, "w", encoding="utf-8") as f:
        f.write(str(int(value)))


# ---------------------------------------------------------------------------
# Host detection + auto-start
# ---------------------------------------------------------------------------

def _primary_ip():
    """This machine's main LAN IPv4 (the address peers should dial)."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))  # no packets sent; picks the route's source IP
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


def _local_ips():
    """Best-effort set of addresses that mean 'this machine'."""
    ips = {"127.0.0.1", "localhost", "::1", "0.0.0.0"}
    try:
        ips.add(socket.gethostbyname(socket.gethostname()))
    except OSError:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))  # no packets sent; just picks the route's source IP
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    return ips


def _is_host(cfg):
    """True if the broker URL points at this machine, so we may auto-start it."""
    if cfg.get("host") is not None:
        return bool(cfg["host"])
    host = urllib.parse.urlparse(cfg["broker_url"]).hostname or ""
    return host in _local_ips()


def _health(cfg):
    try:
        return bool(json.loads(_request(cfg, "GET", "/health", timeout=4)).get("ok"))
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _spawn_detached(cmd, log_path):
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    out = open(log_path, "ab")
    kwargs = {"stdout": out, "stderr": out, "stdin": subprocess.DEVNULL}
    if os.name == "nt":
        # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
        kwargs["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(cmd, **kwargs)


def ensure_broker(cfg, quiet=False, wait=6.0):
    """If the broker is down and this machine is the host, start it in the background."""
    if _health(cfg):
        if not quiet:
            print("Broker already running at %s" % cfg["broker_url"])
        return True
    if not _is_host(cfg):
        if not quiet:
            print("Broker at %s is down — start it on the HOST machine "
                  "(it auto-starts there on first use)." % cfg["broker_url"])
        return False
    port = urllib.parse.urlparse(cfg["broker_url"]).port or DEFAULT_PORT
    cmd = [sys.executable, os.path.abspath(__file__), "serve", "--port", str(port)]
    if cfg.get("token"):
        cmd += ["--token", cfg["token"]]
    _spawn_detached(cmd, BROKER_LOG)
    deadline = time.time() + wait
    while time.time() < deadline:
        time.sleep(0.4)
        if _health(cfg):
            if not quiet:
                print("Started broker on port %d (background)." % port)
            return True
    if not quiet:
        print("Tried to start broker but it didn't respond — see %s" % BROKER_LOG)
    return False


# ---------------------------------------------------------------------------
# Broker (server)
# ---------------------------------------------------------------------------

class Broker:
    """Append-only message log + flat file store, guarded by a lock."""

    def __init__(self, store_dir, token):
        self.store_dir = store_dir
        self.files_dir = os.path.join(store_dir, "files")
        self.log_path = os.path.join(store_dir, "log.jsonl")
        self.token = token
        self.lock = threading.Lock()
        os.makedirs(self.files_dir, exist_ok=True)
        self.next_id = self._scan_max_id() + 1

    def _scan_max_id(self):
        max_id = 0
        if os.path.exists(self.log_path):
            with open(self.log_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        max_id = max(max_id, int(json.loads(line).get("id", 0)))
                    except (ValueError, json.JSONDecodeError):
                        continue
        return max_id

    def append(self, sender, text, files, reply_to):
        with self.lock:
            msg = {
                "id": self.next_id,
                "ts": time.time(),
                "sender": sender,
                "text": text,
                "files": files or [],
                "reply_to": reply_to,
            }
            self.next_id += 1
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(msg, ensure_ascii=False) + "\n")
        return msg["id"]

    def read_all(self):
        msgs = []
        if os.path.exists(self.log_path):
            with open(self.log_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        msgs.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        return msgs

    def poll(self, since, me):
        msgs = self.read_all()
        head = max((m["id"] for m in msgs), default=0)
        out = [m for m in msgs if m["id"] > since and m.get("sender") != me]
        return out, head

    def save_file(self, name, data):
        file_id = uuid.uuid4().hex[:12]
        safe = os.path.basename(name or "file").replace("/", "_").replace("\\", "_")
        path = os.path.join(self.files_dir, file_id + "__" + safe)
        with open(path, "wb") as f:
            f.write(data)
        return file_id, safe

    def find_file(self, file_id):
        prefix = file_id + "__"
        for fn in os.listdir(self.files_dir):
            if fn.startswith(prefix):
                return os.path.join(self.files_dir, fn), fn[len(prefix):]
        return None, None


def make_handler(broker):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass  # quiet

        def _auth_ok(self):
            if not broker.token:
                return True
            return self.headers.get("X-Peer-Token") == broker.token

        def _json(self, code, obj):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _bytes(self, code, data, ctype="application/octet-stream", name=None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            if name:
                self.send_header(
                    "Content-Disposition", 'attachment; filename="%s"' % name
                )
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _read_body(self):
            length = int(self.headers.get("Content-Length", 0))
            return self.rfile.read(length) if length else b""

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            if parsed.path == "/health":
                return self._json(200, {"ok": True, "count": len(broker.read_all())})
            if not self._auth_ok():
                return self._json(401, {"error": "bad token"})
            if parsed.path == "/poll":
                since = int(qs.get("since", ["0"])[0])
                me = qs.get("me", [""])[0]
                msgs, head = broker.poll(since, me)
                return self._json(200, {"messages": msgs, "head": head})
            if parsed.path == "/download":
                file_id = qs.get("file_id", [""])[0]
                path, name = broker.find_file(file_id)
                if not path:
                    return self._json(404, {"error": "no such file"})
                with open(path, "rb") as f:
                    return self._bytes(200, f.read(), name=name)
            return self._json(404, {"error": "unknown route"})

        def do_POST(self):
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            if not self._auth_ok():
                return self._json(401, {"error": "bad token"})
            if parsed.path == "/send":
                try:
                    data = json.loads(self._read_body() or b"{}")
                except json.JSONDecodeError:
                    return self._json(400, {"error": "bad json"})
                if not data.get("sender") or not (data.get("text") or data.get("files")):
                    return self._json(400, {"error": "sender and text/files required"})
                new_id = broker.append(
                    data["sender"], data.get("text", ""),
                    data.get("files", []), data.get("reply_to"),
                )
                return self._json(200, {"id": new_id})
            if parsed.path == "/upload":
                name = qs.get("name", ["file"])[0]
                file_id, safe = broker.save_file(name, self._read_body())
                return self._json(200, {"file_id": file_id, "name": safe})
            return self._json(404, {"error": "unknown route"})

    return Handler


def cmd_serve(args):
    store = args.dir or DEFAULT_STORE
    # Guard against double-start. (Windows sets SO_REUSEADDR, so a second bind would
    # silently succeed and hang instead of erroring — so check health first.)
    if _health({"broker_url": "http://127.0.0.1:%d" % args.port, "token": args.token}):
        print("Broker already running on port %d. Nothing to do." % args.port)
        return
    broker = Broker(store, args.token)
    try:
        server = ThreadingHTTPServer(("0.0.0.0", args.port), make_handler(broker))
    except OSError as e:
        print("Broker not started: port %d already in use (%s)." % (args.port, e))
        return
    os.makedirs(store, exist_ok=True)
    try:
        with open(BROKER_PID, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
    except OSError:
        pass
    print("peer-comms broker listening on 0.0.0.0:%d" % args.port)
    print("  store: %s" % store)
    print("  token: %s" % ("on" if args.token else "off"))
    print("  peers connect to: http://<this-machine-LAN-IP>:%d" % args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped.")
    finally:
        try:
            os.remove(BROKER_PID)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Client helpers
# ---------------------------------------------------------------------------

def _request(cfg, method, path, data=None, raw=False, ctype="application/json", timeout=15):
    url = cfg["broker_url"].rstrip("/") + path
    headers = {}
    if cfg.get("token"):
        headers["X-Peer-Token"] = cfg["token"]
    body = None
    if data is not None:
        if raw:
            body = data
            headers["Content-Type"] = "application/octet-stream"
        else:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = ctype
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def cmd_config(args):
    os.makedirs(CLAUDE_DIR, exist_ok=True)
    cfg = {"broker_url": args.broker_url, "device": args.device}
    if args.token:
        cfg["token"] = args.token
    if args.host:
        cfg["host"] = True
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    print("Saved %s" % CONFIG_PATH)
    print(json.dumps(cfg, indent=2))


def cmd_health(args):
    cfg = load_config()
    try:
        out = json.loads(_request(cfg, "GET", "/health"))
        print("OK — broker reachable at %s (%d messages)" % (cfg["broker_url"], out["count"]))
    except (urllib.error.URLError, OSError, ValueError) as e:
        sys.exit("UNREACHABLE — %s (%s)" % (cfg["broker_url"], e))


def cmd_ensure(args):
    ensure_broker(load_config(), quiet=False)


def cmd_whoami(args):
    """Report this machine's LAN IP and config status — drives autonomous setup."""
    print("device_ip: %s" % _primary_ip())
    print("default_port: %d" % DEFAULT_PORT)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        print("configured: yes")
        print("device: %s" % cfg.get("device"))
        print("broker_url: %s" % cfg.get("broker_url"))
        print("is_host: %s" % ("yes" if _is_host(cfg) else "no"))
    except FileNotFoundError:
        print("configured: no")


def cmd_send(args):
    cfg = load_config()
    ensure_broker(cfg, quiet=True)
    files = []
    for raw_path in (args.files.split(",") if args.files else []):
        path = raw_path.strip()
        if not path:
            continue
        if not os.path.isfile(path):
            sys.exit("File not found: %s" % path)
        with open(path, "rb") as f:
            data = f.read()
        name = os.path.basename(path)
        q = urllib.parse.urlencode({"name": name})
        out = json.loads(_request(cfg, "POST", "/upload?" + q, data=data, raw=True))
        files.append({"file_id": out["file_id"], "name": out["name"]})
    payload = {"sender": cfg["device"], "text": args.text or "", "files": files}
    if args.reply_to:
        payload["reply_to"] = args.reply_to
    out = json.loads(_request(cfg, "POST", "/send", data=payload))
    extra = (" with %d file(s)" % len(files)) if files else ""
    print("Sent message #%d as %s%s" % (out["id"], cfg["device"], extra))


def _fmt_ts(ts):
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))
    except (ValueError, OSError):
        return str(ts)


def cmd_poll(args):
    cfg = load_config()
    ensure_broker(cfg, quiet=True)
    since = read_cursor()
    q = urllib.parse.urlencode({"since": since, "me": cfg["device"]})
    try:
        out = json.loads(_request(cfg, "GET", "/poll?" + q, timeout=4))
    except (urllib.error.URLError, OSError, ValueError) as e:
        # Stay silent on stdout so the UserPromptSubmit hook adds no noise when offline.
        print("[peer-comms] broker unreachable (%s)" % e, file=sys.stderr)
        return
    msgs = out.get("messages", [])
    head = out.get("head", since)

    if not msgs:
        # Silent on purpose: keeps the UserPromptSubmit hook from adding noise.
        if head > since:
            write_cursor(head)
        return

    incoming_dir = os.path.join(os.getcwd(), "peer_incoming")
    print("[peer-comms] %d new message(s) from peer:" % len(msgs))
    for m in msgs:
        line = "--- #%d  from %s  (%s)" % (m["id"], m.get("sender", "?"), _fmt_ts(m.get("ts", 0)))
        if m.get("reply_to"):
            line += "  reply_to=#%d" % m["reply_to"]
        print(line)
        if m.get("text"):
            print(m["text"])
        for fref in m.get("files", []):
            note = "attached: %s (file_id %s)" % (fref.get("name"), fref.get("file_id"))
            if args.download:
                os.makedirs(incoming_dir, exist_ok=True)
                q2 = urllib.parse.urlencode({"file_id": fref["file_id"]})
                data = _request(cfg, "GET", "/download?" + q2)
                dest = os.path.join(incoming_dir, fref.get("name") or fref["file_id"])
                with open(dest, "wb") as f:
                    f.write(data)
                note += " -> downloaded %s" % os.path.relpath(dest)
            else:
                note += " (run with --download to fetch)"
            print(note)
    print("---")
    write_cursor(head)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    p = argparse.ArgumentParser(description="Cross-device Claude Code messaging over LAN.")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="run the broker (on the host machine)")
    s.add_argument("--port", type=int, default=DEFAULT_PORT)
    s.add_argument("--dir", default=None, help="store dir (default ~/.claude/peer_comms)")
    s.add_argument("--token", default=None, help="optional shared secret")
    s.set_defaults(func=cmd_serve)

    c = sub.add_parser("config", help="save broker url + device name")
    c.add_argument("--broker-url", required=True)
    c.add_argument("--device", required=True)
    c.add_argument("--token", default=None)
    c.add_argument("--host", action="store_true",
                   help="force 'I am the host' (auto-detected from broker-url otherwise)")
    c.set_defaults(func=cmd_config)

    h = sub.add_parser("health", help="check broker connectivity")
    h.set_defaults(func=cmd_health)

    e = sub.add_parser("ensure", help="start the broker if down and this machine is the host")
    e.set_defaults(func=cmd_ensure)

    w = sub.add_parser("whoami", help="print this machine's LAN IP + config status")
    w.set_defaults(func=cmd_whoami)

    sn = sub.add_parser("send", help="send a message to the peer")
    sn.add_argument("--text", default="", help="message text")
    sn.add_argument("--files", default="", help="comma-separated file paths to attach")
    sn.add_argument("--reply-to", type=int, default=None, help="id of message being replied to")
    sn.set_defaults(func=cmd_send)

    pl = sub.add_parser("poll", help="fetch new peer messages")
    pl.add_argument("--download", action="store_true", help="download attached files")
    pl.set_defaults(func=cmd_poll)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
