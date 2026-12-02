#!/usr/bin/env bash
# 봇보드 설치 스크립트 (s7bot_futures / scalpbot_futures 와 같은 서버, 별도 폴더 ~/botboard)
#   ./setup.sh            설치 + 자동 시작 등록 (systemd 사용자 서비스, 안 되면 cron @reboot)
#   ./setup.sh --remove   자동 시작 해제 + 중지 (파일은 그대로)
# 봇 폴더와 봇 cron 은 전혀 건드리지 않아요.
set -euo pipefail
cd "$(dirname "$0")"
DIR="$(pwd)"
PY="$(command -v python3 || true)"
SUDO=""; [ "$(id -u)" -ne 0 ] && SUDO="sudo"
UNIT_DIR="$HOME/.config/systemd/user"
UNIT="$UNIT_DIR/botboard.service"

remove_cron() { (crontab -l 2>/dev/null | grep -v '# botboard') | crontab - || true; }

if [ "${1:-}" = "--remove" ]; then
  systemctl --user disable --now botboard.service 2>/dev/null || true
  rm -f "$UNIT"; systemctl --user daemon-reload 2>/dev/null || true
  remove_cron
  pkill -f "$DIR/botboard.py serve" 2>/dev/null || true
  echo "봇보드 자동 시작 해제 + 중지 완료"; exit 0
fi

echo "== 1) python3 확인 (추가 패키지 없음, 표준 라이브러리만 사용)"
if [ -z "$PY" ]; then $SUDO apt-get update -y && $SUDO apt-get install -y python3; PY="$(command -v python3)"; fi
"$PY" --version

echo "== 2) 설정 파일 (botboard.json)"
if [ ! -f botboard.json ]; then cp botboard.example.json botboard.json; echo "botboard.json 생성 (127.0.0.1:8080, SSH 터널 전용)"; fi
chmod 600 botboard.json

echo "== 3) 자체 테스트"
"$PY" botboard.py selftest

echo "== 4) 자동 시작 등록"
# 옛 버전 프로세스(수동 실행, nohup, cron @reboot 등)가 포트를 잡고 있으면 새 버전이 못 떠요 → 이 사용자의 botboard serve 를 모두 정리
systemctl --user stop botboard.service 2>/dev/null || true
pkill -u "$(id -u)" -f "botboard.py serve" 2>/dev/null || true
sleep 1
$SUDO loginctl enable-linger "$USER" >/dev/null 2>&1 || true   # 로그인 안 해도 재부팅 후 서비스가 뜨게
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
if systemctl --user show-environment >/dev/null 2>&1; then
  mkdir -p "$UNIT_DIR"
  cat > "$UNIT" <<UNITEOF
[Unit]
Description=botboard (read-only crypto bot dashboard)
After=network-online.target

[Service]
WorkingDirectory=$DIR
ExecStart=$PY $DIR/botboard.py serve
Restart=on-failure
RestartSec=10
Nice=10
MemoryMax=96M
Environment=PYTHONDONTWRITEBYTECODE=1

[Install]
WantedBy=default.target
UNITEOF
  remove_cron
  systemctl --user daemon-reload
  systemctl --user enable botboard.service >/dev/null
  systemctl --user restart botboard.service
  sleep 2
  systemctl --user --no-pager --lines=3 status botboard.service || true
  HOW="systemd 사용자 서비스 (systemctl --user status botboard)"
else
  echo "systemd 사용자 서비스를 못 써서 cron @reboot 로 등록해요."
  remove_cron
  ( crontab -l 2>/dev/null || true
    echo "@reboot cd $DIR && $PY botboard.py serve >> $DIR/botboard.log 2>&1 # botboard"
  ) | crontab -
  pkill -f "$DIR/botboard.py serve" 2>/dev/null || true
  nohup "$PY" botboard.py serve >> "$DIR/botboard.log" 2>&1 &
  sleep 2
  HOW="cron @reboot (로그: $DIR/botboard.log)"
fi

PORT="$("$PY" -c 'import json;print(json.load(open("botboard.json")).get("port",8080))')"
VER="$(PYTHONDONTWRITEBYTECODE=1 "$PY" -c 'import botboard;print(botboard.VERSION)')"
HZ="$(curl -s -m 5 "http://127.0.0.1:$PORT/healthz" || true)"
if [ "$HZ" = "ok $VER" ]; then echo "✅ 봇보드 $VER 동작 중 (127.0.0.1:$PORT)"
elif echo "$HZ" | grep -q ok; then echo "⚠️ 응답은 오는데 버전이 달라요 ($HZ ≠ ok $VER). 옛 프로세스가 남아 있어요: ps -eo pid,lstart,args | grep '[b]otboard.py serve'"; else echo "⚠️ 응답이 없어요. journalctl --user -u botboard -n 30 으로 확인하세요."; fi
echo
echo "완료. 자동 시작: $HOW"
echo "PC 에서: ssh -i <KEY_FILE> -L $PORT:localhost:$PORT ubuntu@<SERVER_IP>  →  브라우저 http://localhost:$PORT"
