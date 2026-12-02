#!/usr/bin/env bash
# S7봇F (선물) 설치 스크립트: 현물 S7봇·c4bot·단타봇과 같은 서버, 별도 폴더 ~/s7bot_futures
#   ./setup.sh               설치 + cron 등록 (다른 봇 cron 은 건드리지 않음)
#   ./setup.sh --no-cron     설치만
#   ./setup.sh --remove-cron S7봇F cron 만 삭제
set -euo pipefail
cd "$(dirname "$0")"
DIR="$(pwd)"
SUDO=""; [ "$(id -u)" -ne 0 ] && SUDO="sudo"

# '# futures_s7' 표시가 붙은 줄만 지워요. 현물 s7bot 의 '# s7bot' 과 겹치지 않는 이름이라 현물 setup.sh 를 다시 돌려도 이 줄들은 안 지워져요.
remove_cron() { (crontab -l 2>/dev/null | grep -v '# futures_s7') | crontab - || true; }
if [ "${1:-}" = "--remove-cron" ]; then remove_cron; echo "S7봇F cron 삭제 완료"; crontab -l || true; exit 0; fi

echo "== 1) 패키지 확인 (python3, venv, cron)"
if ! python3 -m venv --help >/dev/null 2>&1 || ! command -v crontab >/dev/null; then
  $SUDO apt-get update -y && $SUDO apt-get install -y python3 python3-venv cron curl tzdata
fi
$SUDO systemctl enable --now cron >/dev/null 2>&1 || true

echo "== 2) 시간대 확인 (Asia/Seoul)"
if [ "$(timedatectl show -p Timezone --value 2>/dev/null || echo)" != "Asia/Seoul" ]; then
  $SUDO timedatectl set-timezone Asia/Seoul && $SUDO systemctl restart cron || true
fi
date

echo "== 3) 파이썬 가상환경(.venv)"
python3 -m venv .venv
PY="$DIR/.venv/bin/python"
"$PY" --version

echo "== 4) 설정 파일"
if [ ! -f config.json ]; then cp config.example.json config.json; echo "config.json 생성 (dry_run=true, leverage=1)"; fi
chmod 600 config.json
[ -f .env ] && chmod 600 .env
mkdir -p logs plans

echo "== 5) 자체 테스트 (가짜 선물 거래소, 실제 주문 없음)"
"$PY" s7bot_futures.py selftest

if [ "${1:-}" = "--no-cron" ]; then echo "cron 등록 생략. 끝."; exit 0; fi

echo "== 6) cron 등록 (09:15 실행, 09:45 재시도, 5분마다 tick: 텔레그램 명령 + 재해 손절 확인)"
remove_cron
CUR="$(crontab -l 2>/dev/null || true)"
{
  printf '%s\n' "$CUR" | sed '/^$/d'
  printf '%s\n' "$CUR" | grep -q '^CRON_TZ=Asia/Seoul$' || echo "CRON_TZ=Asia/Seoul"
  echo "15 9 * * * cd $DIR && $PY s7bot_futures.py run >> $DIR/logs/cron.log 2>&1 # futures_s7"
  echo "45 9 * * * cd $DIR && $PY s7bot_futures.py run >> $DIR/logs/cron.log 2>&1 # futures_s7 retry"
  echo "3-59/5 * * * * cd $DIR && $PY s7bot_futures.py tick >> $DIR/logs/tick.log 2>&1 # futures_s7 tick"
} | crontab -
crontab -l
echo
echo "완료. 다음: $PY s7bot_futures.py import-c4  →  $PY s7bot_futures.py set-keys  →  $PY s7bot_futures.py check  →  $PY s7bot_futures.py signal"
