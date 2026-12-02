#!/usr/bin/env bash
# 단타봇F (선물 1배) 설치 스크립트: c4bot·s7bot·현물 단타봇과 같은 서버, 별도 폴더 ~/scalpbot_futures
#   ./setup.sh               설치 + cron 등록 (다른 봇 cron 은 건드리지 않음)
#   ./setup.sh --no-cron     설치만
#   ./setup.sh --remove-cron 단타봇F cron 만 삭제
set -euo pipefail
cd "$(dirname "$0")"
DIR="$(pwd)"
SUDO=""; [ "$(id -u)" -ne 0 ] && SUDO="sudo"

# '# futures_scalp' 표시가 붙은 줄만 지워요. 현물 단타봇의 '# scalpbot' 과 겹치지 않는 이름이라 현물 setup.sh 를 다시 돌려도 이 줄들은 안 지워져요.
remove_cron() { (crontab -l 2>/dev/null | grep -v '# futures_scalp') | crontab - || true; }
if [ "${1:-}" = "--remove-cron" ]; then remove_cron; echo "단타봇F cron 삭제 완료"; crontab -l || true; exit 0; fi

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
if [ ! -f config.json ]; then cp config.example.json config.json; echo "config.json 생성 (dry_run=true, 레버리지 1배 고정)"; fi
chmod 600 config.json
[ -f .env ] && chmod 600 .env
mkdir -p logs

echo "== 5) 자체 테스트 (가짜 선물 거래소/텔레그램, 실제 주문 없음)"
"$PY" scalpbot_futures.py selftest

if [ "${1:-}" = "--no-cron" ]; then echo "cron 등록 생략. 끝."; exit 0; fi

echo "== 6) cron 등록 (03/09/16/21시 회차, :10 재시도, :45 제안 도착 확인, 1분마다 tick)"
remove_cron
CUR="$(crontab -l 2>/dev/null || true)"
{
  printf '%s\n' "$CUR" | sed '/^$/d'
  printf '%s\n' "$CUR" | grep -q '^CRON_TZ=Asia/Seoul$' || echo "CRON_TZ=Asia/Seoul"
  echo "0 3,9,16,21 * * * cd $DIR && $PY scalpbot_futures.py run >> $DIR/logs/cron.log 2>&1 # futures_scalp"
  echo "10 3,9,16,21 * * * cd $DIR && $PY scalpbot_futures.py run >> $DIR/logs/cron.log 2>&1 # futures_scalp retry"
  echo "45 3,9,16,21 * * * cd $DIR && $PY scalpbot_futures.py watchdog >> $DIR/logs/cron.log 2>&1 # futures_scalp watchdog"
  echo "* * * * * cd $DIR && $PY scalpbot_futures.py tick >> $DIR/logs/tick.log 2>&1 # futures_scalp tick"
} | crontab -
crontab -l
echo
echo "완료. 다음: import-c4 → set-token(새 봇) → tgtest → set-feed --copy-spot → set-keys → check  (모두 $PY scalpbot_futures.py ...)"
