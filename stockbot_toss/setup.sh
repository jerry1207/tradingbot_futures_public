#!/usr/bin/env bash
# 토스증권 주식봇 설치. 서버 폴더는 ~/stockbot_toss (저장소 사본과 분리).
#   ./setup.sh            홈으로 복사(필요하면) + venv + config + selftest + systemd 사용자 서비스
#   ./setup.sh --no-service   서비스 등록 생략
#   ./setup.sh --remove       서비스만 해제 (config·.env·일지는 그대로)
# 키는 여기 넣지 마세요. 설치 뒤 set-keys, 그리고 check_readonly.py.
set -euo pipefail
cd "$(dirname "$0")"
SRC="$(pwd)"
DEST="$HOME/stockbot_toss"
UNIT_DIR="$HOME/.config/systemd/user"
UNIT="$UNIT_DIR/stockbot-toss.service"

if [ "${1:-}" = "--remove" ]; then
  systemctl --user disable --now stockbot-toss.service 2>/dev/null || true
  rm -f "$UNIT"
  systemctl --user daemon-reload 2>/dev/null || true
  echo "주식봇 서비스 해제. 파일은 그대로예요."
  exit 0
fi

if [ "$SRC" != "$DEST" ]; then
  mkdir -p "$DEST"
  # 서버 전용 파일은 덮어쓰지 않아요.
  while IFS= read -r rel; do
    [ -n "$rel" ] || continue
    base="$(basename "$rel")"
    case "$rel" in
      logs/*|.venv/*|__pycache__/*|inbox/*|backtest/cache/*) continue;;
    esac
    case "$base" in
      config.json|.env|token_cache.json|tg_offset.json|balance_snapshot.json|STOP) continue;;
    esac
    case "$base" in
      state*.json|journal*.csv|*.pyc) continue;;
    esac
    mkdir -p "$DEST/$(dirname "$rel")"
    cp -p "$SRC/$rel" "$DEST/$rel"
  done < <(cd "$SRC" && find . -type f ! -path './.git/*' | sed 's|^\./||')
  echo "코드를 $DEST 로 복사했어요. 이어서 그 폴더에서 설치해요."
  exec bash "$DEST/setup.sh" "$@"
fi

DIR="$DEST"
SUDO=""; [ "$(id -u)" -ne 0 ] && SUDO="sudo"
echo "== 1) python3 / venv"
if ! python3 -m venv --help >/dev/null 2>&1; then
  $SUDO apt-get update -y && $SUDO apt-get install -y python3 python3-venv
fi
python3 -m venv "$DIR/.venv"
PY="$DIR/.venv/bin/python"
"$PY" --version

echo "== 2) 시간대 (Asia/Seoul 권장)"
date

echo "== 3) 설정"
if [ ! -f "$DIR/config.json" ]; then
  cp "$DIR/config.example.json" "$DIR/config.json"
  echo "config.json 생성 (dry_run=true, 롱만, 1배)"
fi
chmod 600 "$DIR/config.json"
[ -f "$DIR/.env" ] && chmod 600 "$DIR/.env"
mkdir -p "$DIR/logs" "$DIR/inbox"

echo "== 4) 자체 테스트 (네트워크·주문 없음)"
"$PY" "$DIR/stockbot_toss.py" selftest

if [ "${1:-}" = "--no-service" ]; then
  echo "서비스 등록 생략."
  echo "다음: $PY check_readonly.py"
  exit 0
fi

echo "== 5) systemd 사용자 서비스"
$SUDO loginctl enable-linger "$USER" >/dev/null 2>&1 || true
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
if systemctl --user show-environment >/dev/null 2>&1; then
  mkdir -p "$UNIT_DIR"
  cat > "$UNIT" <<EOF
[Unit]
Description=stockbot toss (KR+US equities, dry-run until flagged)
After=network-online.target

[Service]
WorkingDirectory=$DIR
ExecStart=$PY $DIR/stockbot_toss.py serve
Restart=on-failure
RestartSec=15
Nice=10
MemoryMax=256M
Environment=PYTHONDONTWRITEBYTECODE=1

[Install]
WantedBy=default.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable stockbot-toss.service >/dev/null
  systemctl --user restart stockbot-toss.service
  sleep 2
  systemctl --user --no-pager --lines=5 status stockbot-toss.service || true
  echo "서비스: systemctl --user status stockbot-toss"
else
  echo "systemd 사용자 서비스를 쓸 수 없어요. 터미널에서 직접: $PY stockbot_toss.py serve"
fi
echo
echo "완료. 기본은 dry_run=true (주문 없음)."
echo "키를 넣은 뒤:  cd $DIR && $PY check_readonly.py"
echo "실주문은 config.json 의 dry_run 을 false 로 바꾼 뒤에만. 토스에는 모의투자 서버가 없어요."
