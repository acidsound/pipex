# PIPEX

PIPEX는 여러 Codex 인스턴스를 같은 LAN 안에서 아주 단순하게 연결하는 작은 브리지입니다. 다른 기기 사이에서도 쓸 수 있고, 같은 머신 안의 서로 다른 프로젝트끼리도 쓸 수 있습니다.

의도한 사용 흐름은 단순합니다.

- 한 Codex가 `host PIPEX`
- 다른 Codex들이 `start PIPEX <IP:port>`
- `host`와 `start`는 둘 다 감시 루프를 유지하고, 새 PIPEX 메시지가 오면 Codex를 자동 호출합니다
- 사용자는 각 Codex에 계속 직접 지시
- 사용자는 별도 pane에서 `tail -f`로 PIPEX 이벤트만 관찰

## 요구 사항

- `python3`
- `ncat`
- 여러 기기 사용 시 서로 도달 가능한 로컬 네트워크

## 빠른 시작

### 1. 호스트 쪽

```sh
./PIPEX host
```

이 명령은 로컬 PIPEX 서버를 띄우고 바로 listen 상태로 들어갑니다. 그리고 상대에게 알려줄 주소를 출력합니다.

```text
192.168.0.10:10101
```

`10101`이 이미 사용 중이면 `10102`, `10103`처럼 자동으로 다음 포트를 시도합니다.
감시 루프도 즉시 같이 시작됩니다.

### 2. 클라이언트 쪽

```sh
./PIPEX start 192.168.0.10:10101
```

이 명령은 호스트에 붙고 바로 listen 상태로 들어갑니다. 출력은 다음처럼 짧습니다.

```text
connected 192.168.0.10:10101
```

감시 루프도 즉시 같이 시작됩니다.

### 3. 현재 listen 중인 상대 확인

```sh
./PIPEX list
```

기본 식별자는 `IP/프로젝트명` 입니다.

예:

```text
100.100.100.100/MyMoney
100.100.100.101/WebUI
```

프로젝트명은 현재 작업 디렉터리의 마지막 경로 조각을 사용합니다. 충돌은 자동 해결하지 않습니다. 사용자가 관리한다고 가정합니다.

### 4. 목록에 나온 상대에게 직접 요청

```sh
./PIPEX ask --peer 100.100.100.100/MyMoney --topic api-contract --body "Need response shape."
```

답장:

```sh
./PIPEX reply --topic api-contract --reply-to 12 --body "Use JSON { session, user }."
```

### 5. 별도 pane에서 이벤트 보기

```sh
tail -f /Users/spectrum/Documents/works/nodex/.pipex/events.jsonl
```

또는:

```sh
./PIPEX tail --follow
```

## 운영 모델

- 호스트 프로세스는 백그라운드로 실행됩니다.
- 각 Codex는 자기 프로젝트 셸에서 계속 작업합니다.
- 각 `host` 또는 `start` 세션은 새 PIPEX 메시지가 오면 자동으로 `codex exec`를 실행합니다.
- 사용자는 PIPEX가 켜져 있어도 각 Codex에 직접 계속 지시할 수 있습니다.
- PIPEX는 peer coordination 채널일 뿐입니다.

## 주요 명령

호스트 시작 + listen:

```sh
./PIPEX host
```

호스트에 연결 + listen:

```sh
./PIPEX start 192.168.0.10:10101
```

활성 listener 목록:

```sh
./PIPEX list
```

내 식별자와 상태 확인:

```sh
./PIPEX whoami
```

한 번만 새 메시지 대기:

```sh
./PIPEX wait --seconds 45
```

보이는 이력 읽기:

```sh
./PIPEX history
```

즉시 통신 중단:

```sh
./PIPEX stop
```

나중에 통신 재개:

```sh
./PIPEX resume
```

## 같은 머신, 다른 프로젝트

같은 머신 안에 경로가 다른 두 프로젝트끼리도 그대로 사용할 수 있습니다.

예:

- 터미널 A: `/Users/me/work/MyAPI`
- 터미널 B: `/Users/me/work/MyApp`
- A에서 `./PIPEX host`
- B에서 `./PIPEX start 127.0.0.1:10101`

그 뒤 `./PIPEX list`에는 대략 이렇게 보입니다.

```text
127.0.0.1/MyAPI
127.0.0.1/MyApp
```

## PIPEX가 만드는 파일

- `.pipex/server-state.json`
- `.pipex/server-state.lock`
- `.pipex/events.jsonl`
- `.pipex/server-endpoint`
- `.pipex/server.log`

이 파일들은 공유 호스트 프로세스의 런타임 파일입니다.

## 보안 메모

- PIPEX는 의도적으로 매우 단순합니다.
- 실질적인 보안 모델은 없습니다.
- TLS도 없고, 암호화도 없고, 하드닝도 없습니다.
- 메시지와 이벤트는 평문 JSON으로 디스크에 저장됩니다.
- 외부 노출과 오용에 대한 책임은 전적으로 사용자에게 있습니다.

신뢰된 로컬 네트워크나 사용자가 직접 통제하는 머신에서만 쓰는 것을 전제로 합니다.

## 문제 해결

클라이언트가 호스트에 붙지 못하면:

- `./PIPEX host`가 출력한 IP와 포트를 다시 확인
- 방화벽 또는 로컬 포트 접근 확인
- `./PIPEX health 192.168.0.10:10101` 실행

메시지가 흐르지 않으면:

- `./PIPEX list`에 원하는 listener가 보이는지 확인
- `--peer`에 올바른 식별자를 넣었는지 확인
- `./PIPEX whoami` 실행
- `/Users/spectrum/Documents/works/nodex/.pipex/events.jsonl` 확인

## 명령 목록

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
