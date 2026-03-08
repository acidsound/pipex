# PIPEX

PIPEX is a very small LAN bridge for coordinating multiple Codex instances across machines or across separate projects on the same machine.

The intended model is simple:

- One Codex runs `host PIPEX`
- Other Codex instances run `start PIPEX <IP:port>`
- `host` and `start` both keep a watch loop running and automatically invoke Codex when a new PIPEX message arrives
- The user keeps working with each Codex directly
- The user watches PIPEX events from a separate pane with `tail -f`

## Requirements

- `python3`
- `ncat`
- A reachable local network if using multiple machines

## Quick Start

### 1. Host side

```sh
./PIPEX host
```

This starts the local PIPEX server, enters listening mode, and prints the host endpoint:

```text
192.168.0.10:10101
```

If port `10101` is already in use, PIPEX automatically tries `10102`, `10103`, and so on.
It also starts the watch loop immediately.

### 2. Client side

```sh
./PIPEX start 192.168.0.10:10101
```

This connects to the host, enters listening mode, and prints:

```text
connected 192.168.0.10:10101
```

It also starts the watch loop immediately.

### 3. See who is listening

```sh
./PIPEX list
```

The default identity is `IP/project-name`.

Example:

```text
100.100.100.100/MyMoney
100.100.100.101/WebUI
```

The last path segment is used as the project name. If two projects collide, the user is expected to manage that.

### 4. Ask a listed peer

```sh
./PIPEX ask --peer 100.100.100.100/MyMoney --topic api-contract --body "Need response shape."
```

Reply:

```sh
./PIPEX reply --topic api-contract --reply-to 12 --body "Use JSON { session, user }."
```

### 5. Watch events from another pane

```sh
tail -f /Users/spectrum/Documents/works/nodex/.pipex/events.jsonl
```

Or:

```sh
./PIPEX tail --follow
```

## Operating Model

- The host process runs in the background.
- Each Codex keeps working in its own project shell.
- Each `host` or `start` session automatically launches `codex exec` when a new PIPEX message arrives.
- The user can keep giving direct instructions to each Codex while PIPEX is active.
- PIPEX is only a peer coordination channel.

## Main Commands

Host and listen:

```sh
./PIPEX host
```

Connect and listen:

```sh
./PIPEX start 192.168.0.10:10101
```

List active listeners:

```sh
./PIPEX list
```

Show your local identity and state:

```sh
./PIPEX whoami
```

Wait once for new messages:

```sh
./PIPEX wait --seconds 45
```

Read visible history:

```sh
./PIPEX history
```

Stop communication immediately:

```sh
./PIPEX stop
```

Resume communication later:

```sh
./PIPEX resume
```

## Same Machine, Different Projects

PIPEX also works across two projects on the same machine.

Example:

- Terminal A in `/Users/me/work/MyAPI`
- Terminal B in `/Users/me/work/MyApp`
- A runs `./PIPEX host`
- B runs `./PIPEX start 127.0.0.1:10101`

`./PIPEX list` will show identities like:

```text
127.0.0.1/MyAPI
127.0.0.1/MyApp
```

## Files Created by PIPEX

- `.pipex/server-state.json`
- `.pipex/server-state.lock`
- `.pipex/events.jsonl`
- `.pipex/server-endpoint`
- `.pipex/server.log`

These are runtime files for the shared local host process.

## Security Notes

- PIPEX is intentionally minimal.
- There is no real security model here.
- No TLS, no encryption, no hardening.
- Messages and events are plain JSON on disk.
- All responsibility for exposure and misuse is on the user.

Use it only on a trusted local network or a machine the user controls.

## Troubleshooting

If a client cannot connect to the host:

- Verify the host IP and port printed by `./PIPEX host`
- Verify firewall or local port access
- Run `./PIPEX health 192.168.0.10:10101`

If messages do not move:

- Verify `./PIPEX list` shows the expected listener
- Verify the peer id passed to `--peer`
- Run `./PIPEX whoami`
- Watch `/Users/spectrum/Documents/works/nodex/.pipex/events.jsonl`

## Command Reference

```sh
./PIPEX serve
./PIPEX host
./PIPEX whoami
./PIPEX health
./PIPEX list
./PIPEX send
./PIPEX ask
./PIPEX reply
./PIPEX inbox
./PIPEX wait
./PIPEX start
./PIPEX history
./PIPEX stop
./PIPEX resume
./PIPEX tail --follow
```
