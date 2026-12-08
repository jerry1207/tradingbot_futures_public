#!/usr/bin/env bash
# tradingbot-futures 서버 업데이트 스크립트
#
#   ~/tradingbot-futures/update.sh                 전체 업데이트 (s7 + scalp + botboard + stock)
#   ~/tradingbot-futures/update.sh s7              스윙F만   (scalp / botboard / stock 도 같은 방식)
#   ~/tradingbot-futures/update.sh --dry-run       미리보기만 (아무것도 안 바꿈, 자체 테스트는 실행)
#   ~/tradingbot-futures/update.sh status          지금 버전·보류 상태 보기
#   ~/tradingbot-futures/update.sh backups [comp]  백업 목록
#   ~/tradingbot-futures/update.sh rollback scalp  마지막 업데이트 전 코드로 되돌리기
#   ~/tradingbot-futures/update.sh rollback scalp <백업폴더이름>
#   --force                                        롤백 보류를 무시하고 적용
#
# 하는 일: git pull --ff-only → 바뀐 커밋 보여주기 → 바뀐 봇만: 저장소 사본으로 selftest
#          (실패하면 그 봇은 교체 안 함) → 바뀔 코드 파일만 ~/backups/ 에 백업 → .new 로 복사 후 mv 로 교체
#          → VERSION 출력 → check(봇) 또는 재시작+healthz(봇보드) → 요약
# 절대 안 건드리는 것: config.json, .env, botboard.json, capital_ledger.json, allocation.json, balance_snapshot.json, real_trades.json/csv, state*.json, token_cache.json, 일지·income CSV, logs/, .venv/, plans/, crontab
set -uo pipefail

# ── 실행 중 git pull 로 이 파일이 바뀌어도 안전하도록 임시 사본으로 다시 실행 ──
if [ -z "${TB_SELF_COPY:-}" ]; then
  _src="${BASH_SOURCE[0]}"
  TB_REPO_DIR="$(cd "$(dirname "$_src")" && pwd)"
  _tmp="$(mktemp "${TMPDIR:-/tmp}/tb_update.XXXXXX")"
  cp "$_src" "$_tmp"
  TB_SELF_COPY="$_tmp" TB_REPO_DIR="$TB_REPO_DIR" exec bash "$_tmp" "$@"
fi
trap 'rm -f "$TB_SELF_COPY"' EXIT

REPO="$TB_REPO_DIR"
BACKUP_ROOT="$HOME/backups"
STATE_DIR="$HOME/.tradingbot-futures"
KEEP_BACKUPS=10
ALL_COMPS="s7 scalp botboard stock"

comp_dir()   { case "$1" in s7) echo s7bot_futures;; scalp) echo scalpbot_futures;; botboard) echo botboard;; stock) echo stockbot_toss;; esac; }
comp_main()  { case "$1" in s7) echo s7bot_futures.py;; scalp) echo scalpbot_futures.py;; botboard) echo botboard.py;; stock) echo stockbot_toss.py;; esac; }
comp_label() { case "$1" in s7) echo "스윙F(s7)";; scalp) echo "단타F(scalp)";; botboard) echo "봇보드";; stock) echo "주식(toss)";; esac; }
is_comp()    { case "$1" in s7|scalp|botboard|stock) return 0;; *) return 1;; esac; }

# 서버 전용 파일: 저장소에 있어도(있으면 안 되지만) 절대 덮어쓰거나 지우지 않음
is_protected() {
  local rel="$1" base; base="$(basename "$rel")"
  case "$rel" in logs/*|.venv/*|venv/*|plans/*|*/__pycache__/*|__pycache__/*) return 0;; esac
  case "$base" in
    config.json|botboard.json|capital_ledger*.json|allocation.json|balance_snapshot.json|real_trades*.json|.env|.env.*|*.env|state*.json|account_snapshot*.json|income_sync*.json|.income.lock|token_cache.json|tg_offset.json|*.csv|*.log|*.key|*.pem|STOP|.lock|.poll.lock|*.pyc) return 0;;
  esac
  return 1
}

say()  { printf '%s\n' "$*"; }
hr()   { say "────────────────────────────────────────────"; }
die()  { say "❌ $*"; exit 1; }

bot_python() {   # 봇 cron 과 같은 파이썬(.venv)을 씀. 봇보드는 시스템 python3
  local comp="$1" d="$HOME/$(comp_dir "$1")"
  if [ "$comp" != botboard ] && [ -x "$d/.venv/bin/python" ]; then echo "$d/.venv/bin/python"; else command -v python3; fi
}
# 파일 맨 위의 VERSION = "..." 를 읽어요.
# 봇보드 3.0 은 botboard.py 가 아니라 bb/runtime.py 에 있어요. 옛 한 파일 배치도 그대로 읽어요.
_read_version_assign() {
  grep -m1 -E '^VERSION *=' "$1" 2>/dev/null | sed -E 's/^VERSION *= *["'\'']?([^"'\'']*)["'\'']?.*/\1/'
}
file_version() {
  local f="$1" v dir
  [ -n "$f" ] && [ -f "$f" ] || return 0
  v="$(_read_version_assign "$f")"
  if [ -n "$v" ]; then printf '%s\n' "$v"; return 0; fi
  dir="$(dirname "$f")"
  if [ -f "$dir/bb/runtime.py" ]; then
    _read_version_assign "$dir/bb/runtime.py"
  fi
}

# ── 인자 ──
ACTION="update"; DRY=0; FORCE=0; COMPS=(); RB_COMP=""; RB_NAME=""
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run|-n) DRY=1;;
    --force) FORCE=1;;
    -h|--help|help) sed -n '2,18p' "$TB_SELF_COPY" | sed 's/^# \{0,1\}//'; exit 0;;
    all) COMPS=($ALL_COMPS);;
    s7|scalp|botboard|stock) COMPS+=("$1");;
    status) ACTION=status;;
    backups) ACTION=backups; if [ $# -gt 1 ] && is_comp "$2"; then RB_COMP="$2"; shift; fi;;
    rollback) ACTION=rollback; shift
      [ $# -gt 0 ] && is_comp "$1" || die "사용법: update.sh rollback <s7|scalp|botboard|stock> [백업폴더이름]"
      RB_COMP="$1"
      if [ $# -gt 1 ] && [[ "$2" != --* ]]; then RB_NAME="$2"; shift; fi;;
    *) die "모르는 옵션: $1  (update.sh --help)";;
  esac
  shift || true
done
[ ${#COMPS[@]} -eq 0 ] && COMPS=($ALL_COMPS)

mkdir -p "$STATE_DIR/logs" "$BACKUP_ROOT"
chmod 700 "$STATE_DIR" "$BACKUP_ROOT" 2>/dev/null || true
exec 9>"$STATE_DIR/.lock"
flock -n 9 || die "다른 update.sh 가 실행 중이에요. 끝난 뒤 다시 실행하세요."

[ -d "$REPO/.git" ] || die "$REPO 가 git 저장소가 아니에요."
cd "$REPO" || die "$REPO 로 이동 실패"

# ── 공통: 봇 사후 점검 ──
post_check() {   # $1 comp → 0 정상 / 1 경고
  local comp="$1" d="$HOME/$(comp_dir "$1")" main; main="$(comp_main "$1")"
  local ver; ver="$(file_version "$d/$main")"
  if [ "$comp" = botboard ]; then
    local how
    if systemctl --user is-active --quiet botboard 2>/dev/null; then
      how="systemctl --user restart botboard"; systemctl --user restart botboard >"$STATE_DIR/logs/botboard_restart.log" 2>&1
    else
      how="./setup.sh"; ( cd "$d" && ./setup.sh ) >"$STATE_DIR/logs/botboard_restart.log" 2>&1
    fi
    say "   재시작: $how"
    local port hz="" i
    port="$(cd "$d" && python3 -c 'import json;print(json.load(open("botboard.json")).get("port",8080))' 2>/dev/null || echo 8080)"
    for i in 1 2 3 4 5 6 7 8 9 10; do
      hz="$(curl -s -m 3 "http://127.0.0.1:$port/healthz" 2>/dev/null || true)"
      [ "$hz" = "ok $ver" ] && break; sleep 1
    done
    if [ "$hz" = "ok $ver" ]; then say "   healthz: $hz ✅"; return 0; fi
    say "   ⚠️ healthz 응답 '${hz:-없음}' (기대값 'ok $ver')"
    say "      옛 프로세스 확인: ps -eo pid,lstart,args | grep '[b]otboard.py serve'   로그: $STATE_DIR/logs/botboard_restart.log"
    return 1
  else
    local py rc out; py="$(bot_python "$comp")"
    out="$(cd "$d" && timeout 180 "$py" "$main" check 2>&1)"; rc=$?
    printf '%s\n' "$out" | sed 's/^/   │ /'
    if [ "$comp" = stock ] && systemctl --user is-active --quiet stockbot-toss 2>/dev/null; then
      if systemctl --user restart stockbot-toss; then
        say "   재시작: systemctl --user restart stockbot-toss (잔고 스냅샷은 시작 직후, 이후 15분마다)"
      else
        say "   ⚠️ stockbot-toss 재시작 실패. 직접: systemctl --user restart stockbot-toss"
      fi
    fi
    if [ $rc -eq 0 ] && ! printf '%s' "$out" | grep -qE '❌|Traceback'; then return 0; fi
    say "   ⚠️ check 결과를 확인하세요 (종료코드 $rc)"; return 1
  fi
}

trim_backups() {
  local comp="$1" n
  mapfile -t _all < <(ls -1d "$BACKUP_ROOT/${comp}_"* 2>/dev/null | sort)
  n=${#_all[@]}
  if [ "$n" -gt "$KEEP_BACKUPS" ]; then
    local i; for ((i=0; i<n-KEEP_BACKUPS; i++)); do rm -rf -- "${_all[$i]}"; done
  fi
}

atomic_copy() {  # $1 src  $2 dst
  local src="$1" dst="$2"
  mkdir -p "$(dirname "$dst")"
  rm -f -- "$dst.new"
  cp -- "$src" "$dst.new" || return 1
  if [ -x "$src" ]; then chmod +x "$dst.new"; else chmod -x "$dst.new"; fi
  mv -f -- "$dst.new" "$dst"
}

# ═════════════ status ═════════════
if [ "$ACTION" = status ]; then
  say "저장소: $(git log -1 --format='%h %ad %s' --date=format:'%m-%d %H:%M')"
  say "마지막 업데이트 커밋: $(cat "$STATE_DIR/last_commit" 2>/dev/null | cut -c1-7 || echo 없음)"
  for c in $ALL_COMPS; do
    d="$HOME/$(comp_dir "$c")"; m="$(comp_main "$c")"
    hold=""; [ -f "$STATE_DIR/hold_$c" ] && hold="  ⏸ 롤백 후 보류 중"
    say "  $(comp_label "$c"): 서버 $(file_version "$d/$m" || true) / 저장소 $(file_version "$REPO/$(comp_dir "$c")/$m")$hold"
  done
  exit 0
fi

# ═════════════ backups ═════════════
if [ "$ACTION" = backups ]; then
  for c in ${RB_COMP:-$ALL_COMPS}; do
    say "[$(comp_label "$c")]"
    ls -1d "$BACKUP_ROOT/${c}_"* 2>/dev/null | sort -r | while read -r b; do
      say "  $(basename "$b")  $(grep -m1 '^summary=' "$b/.info" 2>/dev/null | cut -d= -f2-)"
    done
  done
  exit 0
fi

# ═════════════ rollback ═════════════
if [ "$ACTION" = rollback ]; then
  c="$RB_COMP"; d="$HOME/$(comp_dir "$c")"; label="$(comp_label "$c")"
  [ -d "$d" ] || die "$d 가 없어요."
  if [ -n "$RB_NAME" ]; then B="$BACKUP_ROOT/$RB_NAME"
  else B="$(ls -1d "$BACKUP_ROOT/${c}_"* 2>/dev/null | grep -v '_rb$' | sort | tail -1)"; fi
  [ -n "$B" ] && [ -d "$B" ] || die "$label 백업이 없어요. (update.sh backups $c)"
  case "$(basename "$B")" in "${c}_"*) ;; *) die "$(basename "$B") 는 $label 백업이 아니에요.";; esac
  mapfile -t RFILES < <(cd "$B" && find . -type f ! -name '.info' ! -name '.new_files' | sed 's|^\./||' | sort)
  mapfile -t NFILES < <(cat "$B/.new_files" 2>/dev/null)
  say "↩️  $label 롤백: $(basename "$B")"
  for f in "${RFILES[@]}"; do say "   되돌림: $f"; done
  for f in "${NFILES[@]}"; do [ -n "$f" ] && say "   삭제(그 업데이트로 새로 생긴 파일): $f"; done
  if [ $DRY -eq 1 ]; then say "(--dry-run: 아무것도 안 바꿨어요)"; exit 0; fi
  ts="$(date +%Y%m%d_%H%M%S)"; RB="$BACKUP_ROOT/${c}_${ts}_rb"; mkdir -p "$RB"
  for f in "${RFILES[@]}" "${NFILES[@]}"; do
    [ -n "$f" ] || continue; is_protected "$f" && continue
    if [ -f "$d/$f" ]; then mkdir -p "$RB/$(dirname "$f")"; cp -p -- "$d/$f" "$RB/$f"; else echo "$f" >> "$RB/.new_files"; fi
  done
  printf 'summary=롤백 직전 상태 (%s 로 되돌리기 전)\n' "$(basename "$B")" > "$RB/.info"
  for f in "${RFILES[@]}"; do is_protected "$f" && continue; atomic_copy "$B/$f" "$d/$f" || die "복사 실패: $f"; done
  for f in "${NFILES[@]}"; do [ -n "$f" ] && ! is_protected "$f" && rm -f -- "$d/$f"; done
  git rev-parse "HEAD:$(comp_dir "$c")" > "$STATE_DIR/hold_$c" 2>/dev/null || true
  trim_backups "$c"
  say "   VERSION: $(file_version "$d/$(comp_main "$c")")"
  post_check "$c" 9>&-; pc=$?
  hr
  say "✅ $label 롤백 완료. 지금 저장소 버전은 다음 수정이 올라올 때까지 자동으로 다시 적용하지 않아요(보류)."
  say "   다시 적용하려면: update.sh $c --force    롤백 직전 상태 백업: $(basename "$RB")"
  [ $pc -eq 0 ] || say "⚠️ 사후 점검에 경고가 있어요. 위 출력을 확인하세요."
  exit 0
fi

# ═════════════ update ═════════════
[ -z "$(git status --porcelain --untracked-files=no)" ] || die "~/tradingbot-futures 안의 파일이 직접 수정돼 있어요. 서버에서 고치지 말고 'git -C $REPO status' 로 확인 후 'git -C $REPO checkout -- .' 하세요."

OLD_HEAD="${TB_OLD_HEAD:-$(git rev-parse HEAD)}"
if [ $DRY -eq 1 ]; then
  say "🔎 미리보기(--dry-run): 서버 파일은 하나도 안 바꿔요"
  git fetch -q origin || die "git fetch 실패 (ssh -T github-tb 로 연결 확인)"
  NEW="$(git rev-parse '@{u}' 2>/dev/null || git rev-parse origin/main)"
  SRC="$(mktemp -d "${TMPDIR:-/tmp}/tb_src.XXXXXX")"; trap 'rm -f "$TB_SELF_COPY"; rm -rf "$SRC"' EXIT
  git archive "$NEW" | tar -x -C "$SRC" || die "저장소 내용 꺼내기 실패"
else
  if [ -z "${TB_OLD_HEAD:-}" ]; then
    git pull --ff-only -q || die "git pull 실패 (서버 사본이 갈라졌거나 연결 문제). ssh -T github-tb 로 연결부터 확인하세요."
  fi
  NEW="$(git rev-parse HEAD)"; SRC="$REPO"
  # update.sh 자체가 바뀌었으면 새 버전으로 다시 실행
  if [ -z "${TB_OLD_HEAD:-}" ] && [ "$OLD_HEAD" != "$NEW" ] && ! git diff --quiet "$OLD_HEAD" "$NEW" -- update.sh; then
    say "🔁 update.sh 가 새 버전으로 바뀌어서 새 버전으로 이어서 실행해요"
    _n="$(mktemp "${TMPDIR:-/tmp}/tb_update.XXXXXX")"; cp "$REPO/update.sh" "$_n"
    flock -u 9; rm -f "$TB_SELF_COPY"
    _args=(); [ $FORCE -eq 1 ] && _args+=(--force); _args+=("${COMPS[@]}")
    TB_SELF_COPY="$_n" TB_REPO_DIR="$REPO" TB_OLD_HEAD="$OLD_HEAD" exec bash "$_n" "${_args[@]}"
  fi
fi

LAST="$(cat "$STATE_DIR/last_commit" 2>/dev/null || true)"
hr
say "📦 저장소: $(git log -1 --format='%h %s' "$NEW")"
if [ -z "$LAST" ] || ! git cat-file -e "${LAST}^{commit}" 2>/dev/null; then
  say "첫 업데이트예요. 최근 커밋:"; git log --oneline --no-decorate -5 "$NEW" | sed 's/^/   /'
elif [ "$LAST" = "$NEW" ]; then
  say "지난 업데이트 이후 새 커밋 없음"
else
  say "지난 업데이트 이후 커밋:"; git log --oneline --no-decorate "$LAST..$NEW" | sed 's/^/   /'
fi
hr

declare -A RESULT VER
ANY_FAIL=0
for c in "${COMPS[@]}"; do
  dir="$(comp_dir "$c")"; main="$(comp_main "$c")"; label="$(comp_label "$c")"; d="$HOME/$dir"
  say "▶ $label  (~/$dir)"
  if [ ! -d "$d" ]; then say "   ⚠️ ~/$dir 가 없어요. 처음 설치는 setup.sh 로 하세요. 건너뜀"; RESULT[$c]="건너뜀(설치 안 됨)"; continue; fi
  if [ -f "$STATE_DIR/hold_$c" ]; then
    if [ $FORCE -eq 0 ] && [ "$(git rev-parse "$NEW:$dir" 2>/dev/null)" = "$(cat "$STATE_DIR/hold_$c")" ]; then
      say "   ⏸ 롤백 후 보류 중 (새 수정이 올라오면 자동 해제, 지금 적용하려면 --force)"; RESULT[$c]="보류(롤백됨)"; VER[$c]="$(file_version "$d/$main")"; continue
    fi
  fi
  mapfile -t FILES < <(git ls-tree -r --name-only "$NEW" -- "$dir/" | sed "s|^$dir/||")
  CHANGED=(); NEWF=()
  for f in "${FILES[@]}"; do
    if is_protected "$f"; then say "   ⚠️ 저장소에 서버 전용 파일이 있어요(무시): $f"; continue; fi
    if [ ! -f "$d/$f" ]; then CHANGED+=("$f"); NEWF+=("$f")
    elif ! cmp -s "$SRC/$dir/$f" "$d/$f"; then CHANGED+=("$f")
    elif [ -x "$SRC/$dir/$f" ] && [ ! -x "$d/$f" ]; then CHANGED+=("$f"); fi
  done
  if [ ${#CHANGED[@]} -eq 0 ]; then
    VER[$c]="$(file_version "$d/$main")"; say "   변경 없음 (VERSION ${VER[$c]})"; RESULT[$c]="변경 없음"
    rm -f "$STATE_DIR/hold_$c"; continue
  fi
  for f in "${CHANGED[@]}"; do
    if printf '%s\n' "${NEWF[@]}" | grep -qxF -- "$f"; then say "   + $f (새 파일)"; else say "   ~ $f"; fi
  done
  say "   새 VERSION: $(file_version "$d/$main" || true) → $(file_version "$SRC/$dir/$main")"

  # 1) 자체 테스트 (저장소 사본에서, 실제 주문·텔레그램 없음)
  py="$(bot_python "$c")"; log="$STATE_DIR/logs/selftest_${c}.log"
  ( cd "$SRC/$dir" && PYTHONDONTWRITEBYTECODE=1 timeout 600 "$py" "$main" selftest ) >"$log" 2>&1 9>&-; rc=$?
  if [ $rc -ne 0 ] || ! grep -q 'selftest OK' "$log"; then
    say "   ❌ 자체 테스트 실패 → $label 은 교체하지 않았어요 (지금 돌고 있는 코드 그대로)"
    tail -15 "$log" | sed 's/^/   │ /'
    RESULT[$c]="❌ selftest 실패, 교체 안 함"; VER[$c]="$(file_version "$d/$main")"; ANY_FAIL=1; continue
  fi
  say "   ✅ selftest OK"
  if [ $DRY -eq 1 ]; then RESULT[$c]="적용 예정 (${#CHANGED[@]}개 파일)"; VER[$c]="$(file_version "$SRC/$dir/$main")"; continue; fi

  # 2) 바뀔 코드 파일만 백업
  ts="$(date +%Y%m%d_%H%M%S)"; B="$BACKUP_ROOT/${c}_${ts}"; mkdir -p "$B"
  for f in "${CHANGED[@]}"; do
    if [ -f "$d/$f" ]; then mkdir -p "$B/$(dirname "$f")"; cp -p -- "$d/$f" "$B/$f"; else echo "$f" >> "$B/.new_files"; fi
  done
  printf 'summary=%s → %s (%s)\nfrom_version=%s\nto_commit=%s\n' "$(file_version "$d/$main")" "$(file_version "$SRC/$dir/$main")" "$(git log -1 --format=%h "$NEW")" "$(file_version "$d/$main")" "$NEW" > "$B/.info"

  # 3) 원자적 교체 (.new 로 복사 → mv)
  okc=1
  for f in "${CHANGED[@]}"; do atomic_copy "$SRC/$dir/$f" "$d/$f" && cmp -s "$SRC/$dir/$f" "$d/$f" || { okc=0; say "   ❌ 복사 실패: $f"; }; done
  trim_backups "$c"
  rm -f "$STATE_DIR/hold_$c"
  VER[$c]="$(file_version "$d/$main")"
  if [ $okc -eq 0 ]; then say "   ❌ 일부 파일 교체 실패. 되돌리려면: update.sh rollback $c"; RESULT[$c]="❌ 교체 실패(롤백 권장)"; ANY_FAIL=1; continue; fi
  say "   교체 완료 · 백업 ~/backups/$(basename "$B") · VERSION ${VER[$c]}"

  # 4) 사후 점검
  if post_check "$c" 9>&-; then RESULT[$c]="✅ 업데이트됨"; else RESULT[$c]="⚠️ 업데이트됨, 점검 경고"; ANY_FAIL=1; fi
done

[ $DRY -eq 0 ] && echo "$NEW" > "$STATE_DIR/last_commit"

hr
if [ $DRY -eq 1 ]; then say "📋 미리보기 결과 (아무것도 안 바꿨어요)"; else say "📋 업데이트 결과"; fi
for c in "${COMPS[@]}"; do say "  - $(comp_label "$c"): ${VER[$c]:-?} · ${RESULT[$c]:-?}"; done
say "  설정·키(.env)·state·일지·logs·.venv·crontab 은 건드리지 않았어요."
if [ $ANY_FAIL -ne 0 ]; then say "⚠️ 확인할 항목이 있어요. 문제 있으면: update.sh rollback <s7|scalp|botboard|stock>"; exit 2; fi
exit 0
