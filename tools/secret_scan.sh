#!/usr/bin/env bash
# 커밋 전 비밀값 검사: 스테이징된 내용에서 서버 전용 파일·키·토큰·비밀번호 해시를 찾으면 exit 1
# 알려진 테스트용 가짜 값(바이낸스 문서 예제 키, 111:AAA_... 같은 더미 토큰)은 허용 목록으로 제외
cd "$(git rev-parse --show-toplevel)" || exit 2
bad=0
names="$(git diff --cached --name-only --diff-filter=ACMR | grep -E '(^|/)(\.env.*|.*\.env|config\.json|botboard\.json|state[^/]*\.json|[^/]*\.csv|[^/]*\.key|[^/]*\.pem|[^/]*\.log|id_[a-z0-9]+)$')"
[ -n "$names" ] && { echo "❌ 서버 전용 파일이 스테이징됨:"; echo "$names"; bad=1; }
ALLOW='NhqPtmdSJYdKjVHjA7PZj4Mge3R5YNiP1e3UZjInClVN65XAbvqqM6A7H5fATj0j|c8db56825ae71d6d79447849e617115f4a920fa2acdcab2b053c4b2838bd6b71|bot123456789:AAAbbbCCC|[0-9]{3}:[A-Z]{3}_[a-z0-9_]+_token_x+|x-access-token:\$\{GITHUB_TRADING_BOTS_TOKEN\}'
PAT='[A-Za-z0-9]{64}|[0-9]{8,10}:AA[A-Za-z0-9_-]{30,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|BEGIN [A-Z ]*PRIVATE KEY|pbkdf2[^"'"'"' ]*\$[0-9]+\$[A-Za-z0-9+/=]{16,}|(api_?key|api_?secret|secret|token|password_hash|feed_secret)["'"'"']?[[:space:]]*[:=][[:space:]]*["'"'"'][^"'"'"'$\{ ]{16,}'
hits="$(git grep --cached -inIE "$PAT" -- . ':!tools/secret_scan.sh' | grep -vE "$ALLOW")"
[ -n "$hits" ] && { echo "❌ 비밀값 의심:"; echo "$hits" | cut -c1-80 | sed -E 's/([A-Za-z0-9_]{6})[A-Za-z0-9_]{10,}/\1…/g'; bad=1; }
[ $bad -eq 0 ] && echo "✅ 비밀값 검사 통과"
exit $bad
