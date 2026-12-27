# Cheap Note 서버 배포와 사용

Docker Engine과 Compose 플러그인이 설치된 서버에서 cheap-note-server 폴더로 이동합니다. 아래 명령은 macOS 또는 Linux 셸 기준입니다. 서버와 프록시는 같은 폴더와 동일한 Compose 프로젝트 이름으로 관리하세요. 이름을 변경하면 다른 볼륨이 연결될 수 있습니다.

## 1. 계정과 저장소 만들기

새 서버는 아래 명령을 한 번 실행합니다. owner를 원하는 사용자 이름으로 바꾸고 12자 이상 비밀번호를 두 번 입력하세요. 비밀번호를 .env에 넣을 필요가 없습니다.

```sh
docker compose run --rm --build server --init owner
```

기존 Python 서버의 계정과 노트를 가져올 경우 위 초기화 대신 기존 서버 폴더에서 아래 명령을 실행하세요. 백업 파일은 새 이름을 사용합니다. 복원은 비어 있는 볼륨에서만 가능합니다.

```sh
umask 077
python3 server.py --backup > migration.sqlite3
docker compose run --rm --build -T server --restore < migration.sqlite3
```

기존 서버를 중지해 포트가 겹치지 않게 한 뒤 아래 구성 중 하나를 선택합니다.

## 2. 접속 방식 선택

### A. 전용 서브도메인과 Caddy

notes.example.com 대신 실제 호스트 이름을 사용합니다. DNS A 또는 AAAA 레코드를 서버로 연결하고 외부에서 TCP 80과 443 포트가 Caddy에 도달하게 설정합니다. 다른 프록시가 이미 이 포트를 사용하면 B 또는 C를 선택하세요.

```sh
cp .env.example .env
# .env에서 NOTE_DOMAIN=notes.example.com 을 실제 도메인으로 변경
docker compose -f compose.yaml -f compose.https.yaml up -d --build --wait
docker compose -f compose.yaml -f compose.https.yaml logs --tail 50 caddy
curl -fsS https://notes.example.com/healthz
```

NOTE_DOMAIN에는 프로토콜, 포트, 경로 없이 호스트 이름만 적습니다. Caddy가 인증서를 발급하고 갱신합니다. 인증서 발급은 컨테이너 시작 후에도 시간이 걸릴 수 있습니다. 재시작과 종료에도 같은 두 개의 -f 옵션을 사용하세요. 기존 .env가 있으면 복사하지 말고 필요한 값만 편집합니다.

### B. 호스트에 설치된 기존 프록시 또는 로컬 전용

```sh
docker compose up -d --build --wait
curl -fsS http://127.0.0.1:8765/healthz
```

기본 API는 호스트의 127.0.0.1에만 열립니다. 포트가 겹치면 .env에 NOTE_PORT를 설정하세요. 기존 프록시의 가상 호스트에서 HTTPS를 처리하고 모든 경로를 http://127.0.0.1:8765 로 전달합니다. 호스트 Caddy는 Caddyfile.example을 참고합니다. Nginx에서는 해당 서브도메인의 TLS server 블록에 다음을 적용합니다.

```nginx
client_max_body_size 128m;
location / {
    proxy_pass http://127.0.0.1:8765;
    proxy_read_timeout 180s;
    proxy_send_timeout 180s;
    access_log off;
}
```

### C. 기존 프록시도 Docker 컨테이너인 경우

.env에 PROXY_NETWORK를 기존 프록시가 연결된 신뢰할 수 있는 Docker 네트워크 이름으로 설정합니다.

```sh
docker compose -f compose.yaml -f compose.proxy.yaml up -d --build --wait
```

프록시에서 notes.example.com의 대상 주소를 http://cheap-note-api:8765 로 설정합니다. 프록시 컨테이너의 127.0.0.1은 프록시 자신입니다.

모든 구성에서 /healthz는 정상일 때 HTTP 200을 반환합니다. /v1 경로와 쿼리 문자열, Authorization 및 If-Match 헤더, POST·PUT·PATCH·DELETE 요청을 그대로 전달하세요. 로그인 페이지로 리디렉션하거나 캐시하면 앱이 연결되지 않습니다. 쿼리에는 노트 제목이 있으므로 프록시 로그에 남지 않게 설정하세요.

## 3. 앱 사용

Apple Silicon용 ZIP을 풀고 Cheap Note.app을 실행합니다. 개발용 로컬 서명 빌드이며 Apple 공증은 받지 않았습니다. 소스 빌드는 cheap-note 폴더에서 macOS는 cargo run -p cheap-note-macos --bin cheap-note, Windows는 cargo run -p cheap-note 명령을 사용합니다.

1. 홈의 **Server**에서 notes.example.com을 입력하면 HTTPS가 붙습니다. 같은 컴퓨터의 로컬 테스트는 http://127.0.0.1:8765 를 입력하세요. 주소 기억 옵션은 서버 주소만 디스크에 저장합니다. 세션은 12시간 후 또는 서버 재시작 시 만료됩니다.
2. 홈에서 노트 한 개를 체크한 뒤 **Server → Upload as new**로 올립니다. 두 번째 컴퓨터에서는 같은 주소와 계정으로 로그인해 **Download copy**로 별도 사본을 받습니다.
3. 편집 후 홈에서 해당 노트를 체크하고 **Update linked copy**로 직접 올립니다. 자동 동기화는 지원하지 않습니다. 다른 기기에서 수정했거나 서버에서 이름을 바꿨다면 최신 사본을 새로 받으세요. 로컬 변경을 별도 파일로 보존하려면 **Upload as new**를 누릅니다. 기존 서버 파일은 유지되고 로컬 연결은 새 파일로 바뀝니다.
4. 검색창에서 제목이나 파일 ID 앞부분을 검색합니다. **Refresh**로 목록을 갱신하세요. 전송 중 **Local notes**로 돌아가도 작업은 계속됩니다. 전송 완료 전에는 앱을 닫지 마세요. 연결이 끊긴 경우 재시도 전에 서버 목록을 확인하세요.
5. **Delete permanently**는 서버 파일을 영구 삭제합니다. 로그아웃해도 다운로드한 파일은 컴퓨터에 남습니다. ZIP은 최대 128 MiB, 압축 해제 후 최대 512 MiB입니다.

## 4. 운영과 백업

SQLite DB는 notes 볼륨에, Caddy 인증서는 certificates 볼륨에 보관합니다. 운영 서버에서 docker compose down -v를 사용하면 볼륨이 삭제됩니다. 백업은 암호화되지 않으므로 접근 권한을 제한하고 다른 저장소에도 보관하세요.

```sh
umask 077
docker compose exec -T server python /app/server.py --backup > "backup-$(date +%Y%m%d-%H%M%S).sqlite3"
# 새 프로젝트의 빈 볼륨으로 복원할 때만 실행
docker compose run --rm --build -T server --restore < backup-file.sqlite3
```

테스트는 python3 -m unittest -v, 형제 프로젝트와의 통합은 python3 client_test.py로 실행합니다. ./smoke.sh는 임시 Compose 프로젝트에서 notes.localhost 인증서와 HTTPS, 파일 보존, 백업을 검증합니다. 18765, 18080, 18443 포트와 curl이 필요합니다.
