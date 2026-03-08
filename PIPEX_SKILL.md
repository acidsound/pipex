---
name: pipex
description: Use PIPEX so two Codex instances can coordinate across projects or machines over a local network without the user relaying messages by hand.
---

# PIPEX Skill

Use this file when the user asks multiple Codex instances to collaborate over the local network or across separate local projects.
Each Codex instance is identified by `IP/project-name` unless explicitly overridden.
Use `PIPEX` as the unique tool name. Do not refer to this workflow as `PIPE`.

Normal operating mode is:
- One Codex runs `./PIPEX host` and becomes the host.
- Other Codex instances run `./PIPEX start <IP:port>` and connect to that host.
- `host` and `start` both run a watch loop. When a new PIPEX message arrives, they invoke Codex automatically to handle it.
- Each Codex instance keeps working in its own project and may also receive direct user input at any time.
- The user watches incoming PIPEX events from a separate pane with `tail -f` semantics.

## Core Rules

1. Treat `./PIPEX` as the communication tool.
2. When the user says `host PIPEX`, run `./PIPEX host`.
3. When the user says `start PIPEX <IP:port>`, connect with `./PIPEX start <IP:port>`.
4. The default local identity is `IP/project-name`. Override it only when needed.
5. When the user says `list PIPEX`, run `./PIPEX list`.
6. Use `./PIPEX list` to inspect active listeners, then use the chosen id as the peer target.
7. If two projects have the same last path segment, do not try to solve it automatically. The user owns that collision.
8. The user may continue directing each Codex separately while PIPEX is active. Treat PIPEX as peer coordination, not as an exclusive control channel.
9. When you need the other machine or project, send a concrete message instead of guessing.
10. When you receive a question addressed to your role, answer it unless the user explicitly told you to stop.
11. `host` and `start` already watch for new messages. Do not start another watcher from inside a watcher task.
12. Keep messages compact and implementation-oriented: include file paths, ports, routes, payload shapes, branch names, or exact requests.
13. Use `--topic` for every outbound message. Reuse the same topic when replying.
14. When replying to a specific question, include `--reply-to <id>`.
15. Before your final user-facing response, run `./PIPEX wait --seconds 2` again so you do not miss a last-minute dependency.
16. If the user intervenes and wants communication to stop, run `./PIPEX stop` immediately and cease PIPEX traffic.

## Commands

Check current local identity:

```sh
./PIPEX whoami
```

Start listening mode:

```sh
./PIPEX start 100.100.100.100:10101
```

Host a local PIPEX server and listen:

```sh
./PIPEX host
```

List active listeners:

```sh
./PIPEX list
```

Stop communication immediately on user request:

```sh
./PIPEX stop
```

Resume later if the user wants the bridge active again:

```sh
./PIPEX resume
```

Follow the shared event log from a separate pane:

```sh
./PIPEX tail --follow
```

Ask the peer a question:

```sh
./PIPEX ask --peer 100.100.100.100/MyMoney --topic api-contract --body "Need response shape."
```

Reply to a specific message:

```sh
./PIPEX reply --topic api-contract --reply-to 12 --body "Use JSON { session, user }."
```

## One-Time Setup

Start the host on one machine:

```sh
./PIPEX host
```

Connect a client from another machine:

```sh
./PIPEX start 192.168.0.10:10101
```
