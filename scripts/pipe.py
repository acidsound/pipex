#!/usr/bin/env python3

from __future__ import annotations

import argparse
import calendar
import fcntl
import json
import os
import shutil
import socket
import socketserver
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse


TOOL_ROOT = Path(__file__).resolve().parent.parent
RUNTIME_DIR = TOOL_ROOT / ".pipex"
DEFAULT_STATE_PATH = RUNTIME_DIR / "server-state.json"
DEFAULT_LOCK_PATH = RUNTIME_DIR / "server-state.lock"
DEFAULT_LOG_PATH = RUNTIME_DIR / "events.jsonl"
DEFAULT_ENDPOINT_PATH = RUNTIME_DIR / "server-endpoint"
DEFAULT_SERVER_LOG_PATH = RUNTIME_DIR / "server.log"
DEFAULT_SKILL_PATH = TOOL_ROOT / "PIPEX_SKILL.md"
DEFAULT_PIPEX_BIN = TOOL_ROOT / "PIPEX"


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=str(path.parent), delete=False
    ) as handle:
        json.dump(data, handle, indent=2, sort_keys=True)
        handle.write("\n")
        temp_name = handle.name
    os.replace(temp_name, path)


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8").strip()


def write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def best_effort_host_ip() -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


def parse_server(value: str) -> tuple[str, int]:
    raw = value.strip()
    if "://" in raw:
        parsed = urlparse(raw)
        if not parsed.hostname or not parsed.port:
            raise SystemExit(f"invalid server value: {value}")
        return parsed.hostname, parsed.port
    if ":" not in raw:
        raise SystemExit(f"invalid server value: {value}")
    host, port_text = raw.rsplit(":", 1)
    if not host or not port_text.isdigit():
        raise SystemExit(f"invalid server value: {value}")
    return host, int(port_text)


def format_endpoint(host: str, port: int) -> str:
    return f"{host}:{port}"


def is_local_host(host: str) -> bool:
    local_hosts = {"127.0.0.1", "localhost", "0.0.0.0", best_effort_host_ip()}
    return host in local_hosts


def pick_available_port(bind_host: str, start_port: int, attempts: int = 100) -> int:
    port = start_port
    for _ in range(attempts):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((bind_host, port))
            return port
        except OSError:
            port += 1
        finally:
            sock.close()
    raise SystemExit(f"no available port found starting from {start_port}")


def default_handshake() -> dict[str, Any]:
    return {
        "sent": False,
        "received": False,
        "confirmed": False,
        "last_hello_id": None,
        "last_peer_hello_id": None,
    }


def default_agent_state() -> dict[str, Any]:
    return {
        "peer": None,
        "cursor": 0,
        "enabled": True,
        "listening": False,
        "last_seen": None,
        "handshake": default_handshake(),
    }


def merge_handshake(value: Any) -> dict[str, Any]:
    handshake = default_handshake()
    if isinstance(value, dict):
        handshake.update(value)
    return handshake


def merge_agent_state(value: Any) -> dict[str, Any]:
    agent_state = default_agent_state()
    if isinstance(value, dict):
        agent_state.update(value)
        agent_state["handshake"] = merge_handshake(value.get("handshake"))
    return agent_state


def display_agent(agent: str) -> str:
    if agent.startswith("/"):
        return agent
    return agent


def print_message(message: dict[str, Any]) -> None:
    reply = (
        f" reply_to={message['reply_to']}"
        if message.get("reply_to") not in (None, "")
        else ""
    )
    print(
        f"[{message['id']}] {message['ts']} "
        f"{message['type']} {display_agent(message['from'])} -> {display_agent(message['to'])} "
        f"topic={message['topic']}{reply}"
    )
    for line in str(message["body"]).splitlines() or [""]:
        print(f"  {line}")


class StateStore:
    def __init__(self, state_path: Path, lock_path: Path, log_path: Path):
        self.state_path = state_path
        self.lock_path = lock_path
        self.log_path = log_path
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.state_path.exists():
            atomic_write_json(self.state_path, {"messages": [], "next_id": 1, "agents": {}})
        self.lock_path.touch(exist_ok=True)
        self.log_path.touch(exist_ok=True)

    def _load_unlocked(self) -> dict[str, Any]:
        data = load_json(self.state_path, {"messages": [], "next_id": 1, "agents": {}})
        if not isinstance(data, dict):
            raise SystemExit(f"invalid state file: {self.state_path}")
        if not isinstance(data.get("agents"), dict):
            data["agents"] = {}
        if not isinstance(data.get("messages"), list):
            data["messages"] = []
        if not isinstance(data.get("next_id"), int):
            data["next_id"] = 1
        return data

    def _ensure_agent(self, data: dict[str, Any], agent: str) -> dict[str, Any]:
        agents = data["agents"]
        agents[agent] = merge_agent_state(agents.get(agent))
        return agents[agent]

    def _find_message(self, data: dict[str, Any], message_id: int) -> dict[str, Any] | None:
        for message in data["messages"]:
            if message["id"] == message_id:
                return message
        return None

    def _append_message(self, data: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        message = {
            "id": data["next_id"],
            "ts": now_iso(),
            "from": payload["from"],
            "to": payload["to"],
            "type": payload["type"],
            "topic": payload["topic"],
            "body": payload["body"],
            "reply_to": payload.get("reply_to"),
        }
        data["messages"].append(message)
        data["next_id"] += 1
        return message

    def _append_event_unlocked(self, event: dict[str, Any]) -> None:
        record = {"ts": now_iso(), **event}
        with self.log_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, sort_keys=True) + "\n")

    def _visible_messages(
        self, data: dict[str, Any], *, agent: str, after: int, limit: int, include_self: bool
    ) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = []
        for message in data["messages"]:
            if message["id"] <= after:
                continue
            visible = message["to"] in (agent, "*")
            if include_self and message["from"] == agent:
                visible = True
            if visible:
                messages.append(message)
            if len(messages) >= limit:
                break
        return messages

    def describe_agent(self, agent: str) -> dict[str, Any]:
        with self.lock_path.open("r+", encoding="utf-8") as lock_handle:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_SH)
            data = self._load_unlocked()
            agent_state = merge_agent_state(data["agents"].get(agent))
            return {
                "agent": agent,
                "peer": agent_state["peer"],
                "cursor": agent_state["cursor"],
                "enabled": agent_state["enabled"],
                "listening": agent_state["listening"],
                "last_seen": agent_state["last_seen"],
                "handshake": agent_state["handshake"],
            }

    def start_listening(self, agent: str) -> dict[str, Any]:
        with self.lock_path.open("r+", encoding="utf-8") as lock_handle:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
            data = self._load_unlocked()
            agent_state = self._ensure_agent(data, agent)
            agent_state["listening"] = True
            agent_state["last_seen"] = now_iso()
            self._append_event_unlocked({"event": "start", "agent": agent})
            atomic_write_json(self.state_path, data)
            return {
                "agent": agent,
                "peer": agent_state["peer"],
                "cursor": agent_state["cursor"],
                "enabled": agent_state["enabled"],
                "listening": agent_state["listening"],
                "last_seen": agent_state["last_seen"],
                "handshake": agent_state["handshake"],
            }

    def list_agents(self, current_agent: str | None, max_idle_seconds: int) -> list[dict[str, Any]]:
        now = time.time()
        with self.lock_path.open("r+", encoding="utf-8") as lock_handle:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_SH)
            data = self._load_unlocked()
            rows: list[dict[str, Any]] = []
            for agent, raw_state in data["agents"].items():
                if current_agent and agent == current_agent:
                    continue
                agent_state = merge_agent_state(raw_state)
                if not agent_state["listening"]:
                    continue
                last_seen = agent_state["last_seen"]
                if last_seen:
                    try:
                        seen_ts = calendar.timegm(
                            time.strptime(last_seen, "%Y-%m-%dT%H:%M:%SZ")
                        )
                    except ValueError:
                        continue
                    if now - seen_ts > max_idle_seconds:
                        continue
                rows.append(
                    {
                        "agent": agent,
                        "peer": agent_state["peer"],
                        "enabled": agent_state["enabled"],
                        "last_seen": agent_state["last_seen"],
                    }
                )
            rows.sort(key=lambda row: row["agent"])
            return rows

    def hello(self, agent: str, peer: str, topic: str, body: str) -> dict[str, Any]:
        with self.lock_path.open("r+", encoding="utf-8") as lock_handle:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
            data = self._load_unlocked()
            agent_state = self._ensure_agent(data, agent)
            peer_state = self._ensure_agent(data, peer)
            message = self._append_message(
                data,
                {
                    "from": agent,
                    "to": peer,
                    "type": "hello",
                    "topic": topic,
                    "body": body,
                },
            )
            agent_state["peer"] = peer
            agent_state["enabled"] = True
            agent_state["handshake"] = default_handshake()
            agent_state["handshake"]["sent"] = True
            agent_state["handshake"]["last_hello_id"] = message["id"]

            peer_state["peer"] = agent
            peer_state["handshake"]["received"] = True
            peer_state["handshake"]["last_peer_hello_id"] = message["id"]

            self._append_event_unlocked(
                {
                    "event": "hello",
                    "agent": agent,
                    "peer": peer,
                    "message_id": message["id"],
                    "topic": topic,
                    "body": body,
                }
            )
            atomic_write_json(self.state_path, data)
            return message

    def ack(self, agent: str, reply_to: int, topic: str, body: str) -> dict[str, Any]:
        with self.lock_path.open("r+", encoding="utf-8") as lock_handle:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
            data = self._load_unlocked()
            hello = self._find_message(data, reply_to)
            if not hello or hello["type"] != "hello":
                raise SystemExit(f"hello message not found for reply-to {reply_to}")
            peer = str(hello["from"])
            agent_state = self._ensure_agent(data, agent)
            peer_state = self._ensure_agent(data, peer)
            message = self._append_message(
                data,
                {
                    "from": agent,
                    "to": peer,
                    "type": "hello-ack",
                    "topic": topic,
                    "body": body,
                    "reply_to": reply_to,
                },
            )
            agent_state["peer"] = peer
            agent_state["enabled"] = True
            agent_state["handshake"]["received"] = True
            agent_state["handshake"]["confirmed"] = True
            agent_state["handshake"]["last_peer_hello_id"] = reply_to

            peer_state["peer"] = agent
            peer_state["handshake"]["confirmed"] = True
            peer_state["handshake"]["last_peer_hello_id"] = reply_to

            self._append_event_unlocked(
                {
                    "event": "hello-ack",
                    "agent": agent,
                    "peer": peer,
                    "message_id": message["id"],
                    "reply_to": reply_to,
                    "topic": topic,
                    "body": body,
                }
            )
            atomic_write_json(self.state_path, data)
            return message

    def send(
        self,
        agent: str,
        *,
        message_type: str,
        topic: str,
        body: str,
        to: str | None,
        reply_to: int | None,
    ) -> dict[str, Any]:
        with self.lock_path.open("r+", encoding="utf-8") as lock_handle:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
            data = self._load_unlocked()
            agent_state = self._ensure_agent(data, agent)
            if not agent_state["enabled"]:
                raise SystemExit(
                    "PIPEX is stopped for this agent. Run `./PIPEX resume` to enable it again."
                )
            peer = to or agent_state["peer"]
            if not peer:
                raise SystemExit("peer is unknown; run `./PIPEX list` and then pass --peer <id>")
            peer_state = self._ensure_agent(data, peer)
            agent_state["peer"] = peer
            peer_state["peer"] = agent
            agent_state["handshake"]["confirmed"] = True
            peer_state["handshake"]["confirmed"] = True
            message = self._append_message(
                data,
                {
                    "from": agent,
                    "to": peer,
                    "type": message_type,
                    "topic": topic,
                    "body": body,
                    "reply_to": reply_to,
                },
            )
            self._append_event_unlocked(
                {
                    "event": "message",
                    "message_type": message_type,
                    "agent": agent,
                    "peer": peer,
                    "message_id": message["id"],
                    "reply_to": reply_to,
                    "topic": topic,
                    "body": body,
                }
            )
            atomic_write_json(self.state_path, data)
            return message

    def stop(self, agent: str, *, topic: str, body: str, silent: bool) -> dict[str, Any] | None:
        with self.lock_path.open("r+", encoding="utf-8") as lock_handle:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
            data = self._load_unlocked()
            agent_state = self._ensure_agent(data, agent)
            agent_state["enabled"] = False
            agent_state["listening"] = False
            if silent:
                self._append_event_unlocked(
                    {
                        "event": "stop",
                        "agent": agent,
                        "peer": agent_state["peer"],
                        "silent": True,
                    }
                )
                atomic_write_json(self.state_path, data)
                return None
            peer = agent_state["peer"]
            if not peer:
                atomic_write_json(self.state_path, data)
                raise SystemExit("peer is unknown; use `./PIPEX stop --silent` or handshake first")
            peer_state = self._ensure_agent(data, peer)
            peer_state["enabled"] = False
            message = self._append_message(
                data,
                {
                    "from": agent,
                    "to": peer,
                    "type": "stop",
                    "topic": topic,
                    "body": body,
                },
            )
            self._append_event_unlocked(
                {
                    "event": "stop",
                    "agent": agent,
                    "peer": peer,
                    "silent": False,
                    "message_id": message["id"],
                    "topic": topic,
                    "body": body,
                }
            )
            atomic_write_json(self.state_path, data)
            return message

    def resume(self, agent: str) -> dict[str, Any]:
        with self.lock_path.open("r+", encoding="utf-8") as lock_handle:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
            data = self._load_unlocked()
            agent_state = self._ensure_agent(data, agent)
            agent_state["enabled"] = True
            agent_state["last_seen"] = now_iso()
            self._append_event_unlocked(
                {
                    "event": "resume",
                    "agent": agent,
                    "peer": agent_state["peer"],
                }
            )
            atomic_write_json(self.state_path, data)
            return {
                "agent": agent,
                "enabled": True,
            }

    def fetch(
        self,
        agent: str,
        *,
        after: int | None,
        wait_seconds: int,
        limit: int,
        include_self: bool,
        peek: bool,
        heartbeat: bool,
    ) -> dict[str, Any]:
        deadline = time.time() + wait_seconds
        while True:
            with self.lock_path.open("r+", encoding="utf-8") as lock_handle:
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
                data = self._load_unlocked()
                agent_state = self._ensure_agent(data, agent)
                if heartbeat:
                    agent_state["listening"] = True
                    agent_state["last_seen"] = now_iso()
                start_after = agent_state["cursor"] if after is None else after
                messages = self._visible_messages(
                    data,
                    agent=agent,
                    after=start_after,
                    limit=limit,
                    include_self=include_self,
                )
                if messages or time.time() >= deadline:
                    if messages and after is None and not peek:
                        agent_state["cursor"] = max(message["id"] for message in messages)
                        atomic_write_json(self.state_path, data)
                    elif heartbeat:
                        atomic_write_json(self.state_path, data)
                    return {
                        "messages": messages,
                        "agent": {
                            "peer": agent_state["peer"],
                            "cursor": agent_state["cursor"],
                            "enabled": agent_state["enabled"],
                            "handshake": agent_state["handshake"],
                        },
                    }
            time.sleep(0.5)


def require_ncat() -> str:
    ncat = shutil.which("ncat")
    if not ncat:
        raise SystemExit("ncat is required but was not found on PATH")
    return ncat


def require_codex() -> str:
    codex = shutil.which("codex")
    if not codex:
        raise SystemExit("codex is required for PIPEX watch mode but was not found on PATH")
    return codex


def request_ncat(host: str, port: int, payload: dict[str, Any]) -> dict[str, Any]:
    ncat = require_ncat()
    result = subprocess.run(
        [ncat, "--no-shutdown", host, str(port)],
        input=json.dumps(payload) + "\n",
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or str(result.returncode)
        raise SystemExit(f"ncat request failed: {detail}")
    line = result.stdout.strip()
    if not line:
        raise SystemExit("empty response from PIPEX server")
    response = json.loads(line)
    if not isinstance(response, dict):
        raise SystemExit("invalid response object from PIPEX server")
    if response.get("ok", True):
        return response
    raise SystemExit(response.get("error", "unknown PIPEX server error"))


def build_watch_prompt(
    *,
    server: str,
    agent: str,
    message: dict[str, Any],
    cwd: Path,
) -> str:
    lines = [
        "Handle one incoming PIPEX message now.",
        f"Read and follow {DEFAULT_SKILL_PATH}.",
        f"Current working directory: {cwd}",
        f"Your PIPEX agent id: {agent}",
        f"Your PIPEX server: {server}",
        f"Use this PIPEX command path: {DEFAULT_PIPEX_BIN}",
        "The environment variable PIPEX_BIN also points to that command path.",
        "The environment variable PIPEX_SERVER is already set for you.",
        "Do not run `./PIPEX host` or `./PIPEX start` from this task.",
        "Do not assume `./PIPEX` exists in the current project.",
        "If the message is a direct request or question, answer with `$PIPEX_BIN reply` using the same topic and `--reply-to`.",
        "If you need anything from the sender, use `$PIPEX_BIN ask --peer <sender>`.",
        "If the message is `stop`, run `$PIPEX_BIN stop --silent` and stop sending PIPEX traffic.",
        "Do the requested work immediately and finish only after the PIPEX response has been sent if one is needed.",
        "Incoming message JSON:",
        json.dumps(message, ensure_ascii=True, indent=2, sort_keys=True),
    ]
    return "\n".join(lines)


def run_watch_agent(args: argparse.Namespace, agent: str, message: dict[str, Any]) -> int:
    if getattr(args, "no_watch", False):
        return 0
    if message.get("type") == "stop":
        return 0
    codex = require_codex()
    host, port = resolve_server(args)
    server = format_endpoint(host, port)
    prompt = build_watch_prompt(
        server=server,
        agent=agent,
        message=message,
        cwd=Path.cwd().resolve(),
    )
    print(f"PIPEX watch handling message {message['id']}")
    result = subprocess.run(
        [
            codex,
            "exec",
            "--skip-git-repo-check",
            "--dangerously-bypass-approvals-and-sandbox",
            "-C",
            str(Path.cwd().resolve()),
            prompt,
        ],
        env={
            **os.environ,
            "PIPEX_BIN": str(DEFAULT_PIPEX_BIN),
            "PIPEX_SERVER": server,
        },
        text=True,
        check=False,
    )
    if result.returncode != 0:
        print(f"PIPEX watch failed for message {message['id']} with exit code {result.returncode}")
    return result.returncode


def make_response(ok: bool, **payload: Any) -> dict[str, Any]:
    return {"ok": ok, **payload}


def handle_request(request: dict[str, Any], *, store: StateStore) -> dict[str, Any]:
    action = str(request.get("action", "")).strip()
    if action == "health":
        return make_response(True, ts=now_iso(), transport="raw-tcp+ncat-client")
    try:
        if action == "whoami":
            agent = str(request.get("agent", "")).strip()
            if not agent:
                return make_response(False, error="agent is required")
            return make_response(True, state=store.describe_agent(agent))
        if action == "start":
            agent = str(request.get("agent", "")).strip()
            if not agent:
                return make_response(False, error="agent is required")
            return make_response(True, state=store.start_listening(agent))
        if action == "list":
            return make_response(
                True,
                agents=store.list_agents(
                    str(request.get("agent", "")).strip() or None,
                    int(request.get("max_idle_seconds", 120)),
                ),
            )
        if action == "hello":
            return make_response(
                True,
                message=store.hello(
                    str(request["agent"]).strip(),
                    str(request["peer"]).strip(),
                    str(request.get("topic", "handshake")).strip(),
                    str(request.get("body", "")).rstrip(),
                ),
            )
        if action == "ack":
            return make_response(
                True,
                message=store.ack(
                    str(request["agent"]).strip(),
                    int(request["reply_to"]),
                    str(request.get("topic", "handshake")).strip(),
                    str(request.get("body", "")).rstrip(),
                ),
            )
        if action == "send":
            return make_response(
                True,
                message=store.send(
                    str(request["agent"]).strip(),
                    message_type=str(request["type"]).strip(),
                    topic=str(request["topic"]).strip(),
                    body=str(request["body"]).rstrip(),
                    to=str(request["to"]).strip() if request.get("to") else None,
                    reply_to=int(request["reply_to"]) if request.get("reply_to") is not None else None,
                ),
            )
        if action == "stop":
            return make_response(
                True,
                message=store.stop(
                    str(request["agent"]).strip(),
                    topic=str(request.get("topic", "control")).strip(),
                    body=str(request.get("body", "")).rstrip(),
                    silent=bool(request.get("silent", False)),
                ),
            )
        if action == "resume":
            return make_response(True, state=store.resume(str(request["agent"]).strip()))
        if action == "fetch":
            return make_response(
                True,
                **store.fetch(
                    str(request["agent"]).strip(),
                    after=int(request["after"]) if request.get("after") is not None else None,
                    wait_seconds=max(0, min(int(request.get("wait", 0)), 300)),
                    limit=max(1, min(int(request.get("limit", 100)), 500)),
                    include_self=bool(request.get("include_self", False)),
                    peek=bool(request.get("peek", False)),
                    heartbeat=bool(request.get("heartbeat", False)),
                ),
            )
    except KeyError as exc:
        return make_response(False, error=f"missing field: {exc.args[0]}")
    except SystemExit as exc:
        return make_response(False, error=str(exc))
    return make_response(False, error=f"unknown action: {action}")


class PipeTCPHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        line = self.rfile.readline().decode("utf-8").strip()
        if not line:
            response = make_response(False, error="empty request")
        else:
            try:
                request = json.loads(line)
                if not isinstance(request, dict):
                    raise ValueError("request must be a JSON object")
            except Exception as exc:  # noqa: BLE001
                response = make_response(False, error=f"invalid JSON request: {exc}")
            else:
                response = handle_request(
                    request,
                    store=self.server.pipe_store,  # type: ignore[attr-defined]
                )
        self.wfile.write((json.dumps(response) + "\n").encode("utf-8"))
        self.wfile.flush()


class PipeTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True


def resolve_agent(args: argparse.Namespace) -> str:
    if getattr(args, "agent", None):
        return str(args.agent)
    env_agent = os.environ.get("PIPEX_AGENT")
    if env_agent:
        return env_agent
    project_name = Path.cwd().resolve().name or "root"
    return f"{best_effort_host_ip()}/{project_name}"


def resolve_peer_arg(args: argparse.Namespace) -> str | None:
    peer = getattr(args, "peer", None)
    if peer:
        return str(peer)
    env_peer = os.environ.get("PIPEX_PEER")
    if env_peer:
        return env_peer
    return None


def resolve_server(args: argparse.Namespace) -> tuple[str, int]:
    value = (
        getattr(args, "server_pos", None)
        or getattr(args, "server", None)
        or os.environ.get("PIPEX_SERVER")
        or (read_text(DEFAULT_ENDPOINT_PATH) if DEFAULT_ENDPOINT_PATH.exists() else "")
    )
    if not value:
        raise SystemExit("server is required; use --server HOST:PORT or PIPEX_SERVER")
    return parse_server(str(value))


def send_request(args: argparse.Namespace, payload: dict[str, Any]) -> dict[str, Any]:
    host, port = resolve_server(args)
    return request_ncat(host, port, payload)


def cmd_serve(args: argparse.Namespace) -> int:
    state_file = Path(args.state_file) if args.state_file else DEFAULT_STATE_PATH
    lock_file = Path(args.lock_file) if args.lock_file else DEFAULT_LOCK_PATH
    log_file = Path(args.log_file) if args.log_file else DEFAULT_LOG_PATH
    endpoint_file = Path(args.endpoint_file) if args.endpoint_file else DEFAULT_ENDPOINT_PATH
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    lock_file.touch(exist_ok=True)
    store = StateStore(state_file, lock_file, log_file)
    advertise_host = args.advertise_host or best_effort_host_ip()
    write_text(endpoint_file, format_endpoint("127.0.0.1", args.port))
    server = PipeTCPServer((args.bind, args.port), PipeTCPHandler)
    server.pipe_store = store  # type: ignore[attr-defined]
    print(f"PIPEX server listening on {args.bind}:{args.port}")
    print(f"Advertise endpoint: {advertise_host}:{args.port}")
    print("Transport: raw TCP line protocol, recommended client: ncat")
    print(f"State file: {state_file}")
    print(f"Log file: {log_file}")
    print(f"Endpoint file: {endpoint_file}")
    print(
        "Security: no TLS, no encryption, no authentication. "
        "Use only on an isolated network and at your own risk."
    )
    try:
        server.serve_forever()
        return 0
    except KeyboardInterrupt:
        print("\nStopping PIPEX server.")
        return 0


def cmd_whoami(args: argparse.Namespace) -> int:
    agent = resolve_agent(args)
    host, port = resolve_server(args)
    response = send_request(args, {"action": "whoami", "agent": agent})
    payload = {
        "agent": agent,
        "server": format_endpoint(host, port),
        **response["state"],
    }
    print(json.dumps(payload, indent=2))
    return 0


def cmd_health(args: argparse.Namespace) -> int:
    response = send_request(args, {"action": "health"})
    print(json.dumps(response, indent=2))
    return 0


def cmd_hello(args: argparse.Namespace) -> int:
    agent = resolve_agent(args)
    peer = resolve_peer_arg(args)
    if not peer:
        raise SystemExit("peer is required for hello; use --peer PATH or PIPEX_PEER")
    body = args.body or f"hello from {agent}; expecting peer {peer}; handshake requested"
    response = send_request(
        args,
        {
            "action": "hello",
            "agent": agent,
            "peer": peer,
            "topic": args.topic,
            "body": body,
        },
    )
    print_message(response["message"])
    return 0


def cmd_ack(args: argparse.Namespace) -> int:
    agent = resolve_agent(args)
    body = args.body or f"hello acknowledged by {agent}"
    response = send_request(
        args,
        {
            "action": "ack",
            "agent": agent,
            "reply_to": args.reply_to,
            "topic": args.topic,
            "body": body,
        },
    )
    print_message(response["message"])
    return 0


def resolve_body(args: argparse.Namespace) -> str:
    if args.body:
        return args.body
    if getattr(args, "stdin", False):
        return sys.stdin.read().rstrip("\n")
    raise SystemExit("body is required; use --body or --stdin")


def cmd_send_like(args: argparse.Namespace, message_type: str) -> int:
    agent = resolve_agent(args)
    response = send_request(
        args,
        {
            "action": "send",
            "agent": agent,
            "type": message_type,
            "topic": args.topic,
            "body": resolve_body(args),
            "to": resolve_peer_arg(args),
            "reply_to": getattr(args, "reply_to", None),
        },
    )
    print_message(response["message"])
    return 0


def cmd_fetch(args: argparse.Namespace, include_self: bool) -> int:
    agent = resolve_agent(args)
    response = send_request(
        args,
        {
            "action": "fetch",
            "agent": agent,
            "after": args.after,
            "wait": args.seconds,
            "limit": args.limit,
            "include_self": include_self or args.include_self,
            "peek": args.peek,
            "heartbeat": getattr(args, "heartbeat", False),
        },
    )
    messages = response["messages"]
    if args.json:
        print(json.dumps(response, indent=2))
        return 0
    if not messages:
        print("No new messages.")
        return 0
    for message in messages:
        print_message(message)
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    agent = resolve_agent(args)
    response = send_request(
        args,
        {
            "action": "stop",
            "agent": agent,
            "topic": args.topic,
            "body": args.body or "User interrupted. Stop PIPEX communication until resumed.",
            "silent": args.silent,
        },
    )
    if response.get("message"):
        print_message(response["message"])
    print(f"PIPEX disabled for {agent}")
    return 0


def cmd_resume(args: argparse.Namespace) -> int:
    agent = resolve_agent(args)
    send_request(args, {"action": "resume", "agent": agent})
    print(f"PIPEX enabled for {agent}")
    return 0


def spawn_local_server(args: argparse.Namespace) -> tuple[str, int]:
    requested_port = args.port or 10101
    bind_host = getattr(args, "bind", None) or "0.0.0.0"
    chosen_port = pick_available_port(bind_host, requested_port)
    endpoint = format_endpoint("127.0.0.1", chosen_port)
    write_text(DEFAULT_ENDPOINT_PATH, endpoint)

    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "serve",
        "--bind",
        bind_host,
        "--port",
        str(chosen_port),
        "--advertise-host",
        best_effort_host_ip(),
        "--endpoint-file",
        str(DEFAULT_ENDPOINT_PATH),
        "--log-file",
        str(DEFAULT_LOG_PATH),
        "--state-file",
        str(DEFAULT_STATE_PATH),
        "--lock-file",
        str(DEFAULT_LOCK_PATH),
    ]

    DEFAULT_SERVER_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with DEFAULT_SERVER_LOG_PATH.open("a", encoding="utf-8") as handle:
        subprocess.Popen(
            command,
            stdout=handle,
            stderr=handle,
            stdin=subprocess.DEVNULL,
            cwd=str(TOOL_ROOT),
            start_new_session=True,
        )

    for _ in range(20):
        time.sleep(0.25)
        try:
            response = request_ncat("127.0.0.1", chosen_port, {"action": "health"})
            if response.get("ok"):
                return "127.0.0.1", chosen_port
        except SystemExit:
            continue
    raise SystemExit(f"failed to start local PIPEX server on {endpoint}")


def listen_loop(args: argparse.Namespace, agent: str) -> int:
    send_request(args, {"action": "start", "agent": agent})
    print(f"PIPEX listening as {agent}")
    try:
        while True:
            response = send_request(
                args,
                {
                    "action": "fetch",
                    "agent": agent,
                    "after": args.after,
                    "wait": args.seconds,
                    "limit": args.limit,
                    "include_self": args.include_self,
                    "peek": args.peek,
                    "heartbeat": True,
                },
            )
            messages = response["messages"]
            if args.json:
                if messages:
                    print(json.dumps(response, indent=2))
                continue
            for message in messages:
                print_message(message)
                run_watch_agent(args, agent, message)
                if message.get("type") == "stop":
                    return 0
    except KeyboardInterrupt:
        return 0


def cmd_start(args: argparse.Namespace) -> int:
    host, port = resolve_server(args)
    args.server = format_endpoint(host, port)
    write_text(DEFAULT_ENDPOINT_PATH, args.server)
    agent = resolve_agent(args)
    response = send_request(args, {"action": "health"})
    if not response.get("ok"):
        raise SystemExit(f"unable to reach PIPEX server at {host}:{port}")
    print(f"connected {host}:{port}")
    return listen_loop(args, agent)


def cmd_host(args: argparse.Namespace) -> int:
    host, port = spawn_local_server(args)
    args.server = format_endpoint(host, port)
    print(f"{best_effort_host_ip()}:{port}")
    return listen_loop(args, resolve_agent(args))


def cmd_list(args: argparse.Namespace) -> int:
    agent = resolve_agent(args)
    response = send_request(
        args,
        {
            "action": "list",
            "agent": agent,
            "max_idle_seconds": args.max_idle_seconds,
        },
    )
    agents = response["agents"]
    if args.json:
        print(json.dumps(response, indent=2))
        return 0
    for row in agents:
        print(row["agent"])
    if not agents:
        print("No active PIPEX listeners.")
    return 0


def read_last_lines(path: Path, limit: int) -> list[str]:
    if limit <= 0 or not path.exists():
        return []
    with path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        position = handle.tell()
        buffer = bytearray()
        line_count = 0
        while position > 0 and line_count <= limit:
            step = min(4096, position)
            position -= step
            handle.seek(position)
            chunk = handle.read(step)
            buffer[:0] = chunk
            line_count = buffer.count(b"\n")
        lines = buffer.decode("utf-8", errors="replace").splitlines()
        return lines[-limit:]


def cmd_tail(args: argparse.Namespace) -> int:
    log_path = Path(args.log_file) if args.log_file else DEFAULT_LOG_PATH
    if args.json:
        for line in read_last_lines(log_path, args.lines):
            print(line)
    else:
        for line in read_last_lines(log_path, args.lines):
            print(line)
    if not args.follow:
        return 0
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.touch(exist_ok=True)
    with log_path.open("r", encoding="utf-8") as handle:
        handle.seek(0, os.SEEK_END)
        try:
            while True:
                line = handle.readline()
                if line:
                    print(line, end="")
                    continue
                time.sleep(0.5)
        except KeyboardInterrupt:
            return 0


def add_runtime_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--server", help="Server endpoint as HOST:PORT.")
    parser.add_argument("server_pos", nargs="?", help="Server endpoint as HOST:PORT.")
    parser.add_argument(
        "--agent",
        help="Agent identity. Defaults to IP/project-name.",
    )


def add_body_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--body", help="Message body.")
    parser.add_argument("--stdin", action="store_true", help="Read message body from stdin.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="PIPEX",
        description="Small LAN message bridge for coordinating multiple Codex instances.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    serve = subparsers.add_parser("serve", help="Run the PIPEX TCP server.")
    serve.add_argument("--bind", default="127.0.0.1", help="Bind address.")
    serve.add_argument("--port", type=int, default=8765, help="TCP port.")
    serve.add_argument("--state-file", help="Server state JSON path.")
    serve.add_argument("--lock-file", help="Server lock file path.")
    serve.add_argument("--log-file", help="Append-only JSONL event log path.")
    serve.add_argument("--endpoint-file", help="Local endpoint discovery file path.")
    serve.add_argument("--advertise-host", help="Host/IP printed for peers.")
    serve.set_defaults(func=cmd_serve)

    host_cmd = subparsers.add_parser(
        "host", help="Start a local PIPEX server and enter listening mode."
    )
    host_cmd.add_argument("--bind", default="0.0.0.0")
    host_cmd.add_argument("--port", type=int, default=10101)
    host_cmd.add_argument("--agent", help="Agent identity. Defaults to IP/project-name.")
    host_cmd.add_argument("--seconds", type=int, default=45)
    host_cmd.add_argument("--limit", type=int, default=100)
    host_cmd.add_argument("--include-self", action="store_true")
    host_cmd.add_argument("--peek", action="store_true")
    host_cmd.add_argument("--after", type=int)
    host_cmd.add_argument("--no-watch", action="store_true")
    host_cmd.add_argument("--json", action="store_true")
    host_cmd.set_defaults(func=cmd_host)

    whoami = subparsers.add_parser("whoami", help="Print current server-side agent state.")
    add_runtime_args(whoami)
    whoami.set_defaults(func=cmd_whoami)

    health = subparsers.add_parser("health", help="Check server health.")
    add_runtime_args(health)
    health.set_defaults(func=cmd_health)

    list_cmd = subparsers.add_parser("list", help="List active PIPEX listeners.")
    add_runtime_args(list_cmd)
    list_cmd.add_argument("--max-idle-seconds", type=int, default=120)
    list_cmd.add_argument("--json", action="store_true")
    list_cmd.set_defaults(func=cmd_list)

    hello = subparsers.add_parser("hello", help="Start identity handshake with a peer.")
    add_runtime_args(hello)
    hello.add_argument("--peer", required=False, help="Peer identity, usually an absolute path.")
    hello.add_argument("--topic", default="handshake", help="Handshake topic.")
    hello.add_argument("--body", help="Optional handshake message.")
    hello.set_defaults(func=cmd_hello)

    ack = subparsers.add_parser("ack", help="Acknowledge a peer hello.")
    add_runtime_args(ack)
    ack.add_argument("--reply-to", type=int, required=True)
    ack.add_argument("--topic", default="handshake", help="Handshake topic.")
    ack.add_argument("--body", help="Optional acknowledgment message.")
    ack.set_defaults(func=cmd_ack)

    for name, message_type in (("send", None), ("ask", "ask"), ("reply", "answer")):
        sub = subparsers.add_parser(name, help=f"{name.capitalize()} a message.")
        add_runtime_args(sub)
        sub.add_argument("--peer", help="Override peer identity.")
        sub.add_argument("--topic", required=True, help="Short topic key.")
        add_body_args(sub)
        if name == "send":
            sub.add_argument("--type", default="note", help="Message type.")
            sub.set_defaults(func=lambda args: cmd_send_like(args, args.type))
        elif name == "ask":
            sub.set_defaults(func=lambda args: cmd_send_like(args, "ask"))
        else:
            sub.add_argument("--reply-to", type=int, required=True)
            sub.set_defaults(func=lambda args: cmd_send_like(args, "answer"))

    inbox = subparsers.add_parser("inbox", help="Fetch new messages and advance the server cursor.")
    add_runtime_args(inbox)
    inbox.add_argument("--seconds", type=int, default=0)
    inbox.add_argument("--limit", type=int, default=100)
    inbox.add_argument("--include-self", action="store_true")
    inbox.add_argument("--peek", action="store_true")
    inbox.add_argument("--after", type=int)
    inbox.add_argument("--json", action="store_true")
    inbox.set_defaults(func=lambda args: cmd_fetch(args, False))

    wait = subparsers.add_parser("wait", help="Long-poll for new messages.")
    add_runtime_args(wait)
    wait.add_argument("--seconds", type=int, default=45)
    wait.add_argument("--limit", type=int, default=100)
    wait.add_argument("--include-self", action="store_true")
    wait.add_argument("--peek", action="store_true")
    wait.add_argument("--after", type=int)
    wait.add_argument("--json", action="store_true")
    wait.set_defaults(func=lambda args: cmd_fetch(args, False))

    start = subparsers.add_parser(
        "start", help="Enter continuous listening mode until interrupted."
    )
    add_runtime_args(start)
    start.add_argument("--bind", default="0.0.0.0")
    start.add_argument("--seconds", type=int, default=45)
    start.add_argument("--limit", type=int, default=100)
    start.add_argument("--include-self", action="store_true")
    start.add_argument("--peek", action="store_true")
    start.add_argument("--after", type=int)
    start.add_argument("--no-watch", action="store_true")
    start.add_argument("--json", action="store_true")
    start.set_defaults(func=cmd_start)

    history = subparsers.add_parser("history", help="Fetch visible history including self.")
    add_runtime_args(history)
    history.add_argument("--after", type=int, default=0)
    history.add_argument("--limit", type=int, default=200)
    history.add_argument("--include-self", action="store_true")
    history.add_argument("--peek", action="store_true", default=True)
    history.add_argument("--json", action="store_true")
    history.add_argument("--seconds", type=int, default=0)
    history.set_defaults(func=lambda args: cmd_fetch(args, True))

    stop = subparsers.add_parser("stop", help="Disable this agent and optionally the paired peer.")
    add_runtime_args(stop)
    stop.add_argument("--topic", default="control", help="Stop topic.")
    stop.add_argument("--body", help="Optional stop reason.")
    stop.add_argument("--silent", action="store_true", help="Disable only the local agent.")
    stop.set_defaults(func=cmd_stop)

    resume = subparsers.add_parser("resume", help="Re-enable the local agent.")
    add_runtime_args(resume)
    resume.set_defaults(func=cmd_resume)

    tail = subparsers.add_parser("tail", help="Follow the append-only PIPEX event log.")
    tail.add_argument("--log-file", help="Log file path. Defaults to .pipex/events.jsonl.")
    tail.add_argument("--lines", type=int, default=20, help="Number of recent lines to print first.")
    tail.add_argument("--follow", action="store_true", help="Keep following appended events.")
    tail.add_argument("--json", action="store_true", help="Print raw JSONL.")
    tail.set_defaults(func=cmd_tail)

    return parser


def main() -> int:
    args = build_parser().parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
