# 패치 작업 순서 (피코용)

저장소: https://github.com/<OWNER>/tradingbot_futures_public (public, branch `main`)
박스 작업 사본: `/workspace/tradingbot-futures` ← **이게 원본(canonical)**. 앞으로 코드는 여기서 고쳐요.
- `/workspace/s7bot_futures`, `/workspace/scalpbot_futures` 는 초기 커밋 시점 사본(이후 갱신 안 함).
- `/workspace/botboard` 는 옛 v1.0 (현물용) — 쓰지 말 것. 배포본 2.0.1 은 이 저장소의 `botboard/` (= `/workspace/bbf/botboard`).

## 1. 고치기
```bash
cd /workspace/tradingbot-futures
# <comp>/ 아래 코드 수정. 동작이 바뀌면 VERSION 올리기 (예: 1.1.2-futures-wait)
```
- 서버 전용 파일(config.json, .env, botboard.json, state*.json, *.csv, logs/)은 절대 만들지/커밋하지 않기. update.sh 도 이런 이름은 무시해요.
- 새 동작에는 selftest 케이스 추가.

## 2. 테스트
```bash
(cd s7bot_futures    && PYTHONDONTWRITEBYTECODE=1 python3 s7bot_futures.py selftest)
(cd scalpbot_futures && PYTHONDONTWRITEBYTECODE=1 python3 scalpbot_futures.py selftest)
(cd botboard         && PYTHONDONTWRITEBYTECODE=1 python3 botboard.py selftest)
bash -n update.sh
```
update.sh 를 고쳤으면 모의 서버로 끝까지 시험: `/tmp/tbtest/setup_mock.sh` (가짜 HOME + 로컬 bare 저장소 + systemctl/crontab shim), `/tmp/tbtest/sums.sh` 로 보호 파일 해시 비교.

## 3. 비밀값 검사 → 커밋 → 푸시
```bash
git add -A
tools/secret_scan.sh || exit 1      # 서버 전용 파일·키·토큰·해시 있으면 중단
git -c user.name="피코" -c user.email="pico@users.noreply.github.com" commit -m "단타F 1.1.2: ○○ 수정"   # 한국어 메시지
git push "https://x-access-token:${GITHUB_TRADING_BOTS_TOKEN}@github.com/<OWNER>/tradingbot_futures_public.git" main 2>&1 | sed 's/github_pat_[A-Za-z0-9_]*/***/g; s/x-access-token:[^@]*@/x-access-token:***@/g'
git ls-remote "https://x-access-token:${GITHUB_TRADING_BOTS_TOKEN}@github.com/<OWNER>/tradingbot_futures_public.git" main | cut -c1-12
git fetch "https://x-access-token:${GITHUB_TRADING_BOTS_TOKEN}@github.com/<OWNER>/tradingbot_futures_public.git" main 2>/dev/null   # 필요시
```
- 토큰은 **절대 출력·파일 저장 금지** (.git/config 에 remote URL 로 넣지 말 것 → `origin` remote 는 토큰 없는 https URL 만).
- 박스→GitHub SSH 는 막혀 있음. HTTPS + 위 env 변수만 사용. 토큰(fine-grained, 이 저장소 contents R/W)은 만료가 짧으니 401/403 이면 운영자에게 재발급 요청.

## 4. 운영자에게 안내
서버에서 한 줄:
```bash
~/tradingbot-futures/update.sh          # (먼저 보고 싶으면 --dry-run)
```
기대 결과(바뀐 봇의 새 VERSION, selftest OK, check/healthz)를 같이 알려주기. 문제 시 `update.sh rollback <s7|scalp|botboard>`.

## 서버 구조 메모
- 서버 사본: `~/tradingbot-futures` (읽기 전용 배포 키 `~/.ssh/tradingbot_deploy`, `~/.ssh/config` Host `github-tb`)
- update.sh 상태: `~/.tradingbot-futures/` (last_commit, hold_<comp>, logs/), 백업 `~/backups/<comp>_<ts>/` (봇마다 10개)
- 봇은 cron 이 `.venv/bin/python` 으로 실행 (표준 라이브러리만 사용). 봇보드는 systemd --user `botboard` (또는 setup.sh 의 cron @reboot).
- 저장소에서 삭제한 파일은 서버에서 자동 삭제 안 됨 → 필요하면 별도 명령 안내.
- 새 봇/새 cron 은 update.sh 대상 아님 → setup.sh 안내.
