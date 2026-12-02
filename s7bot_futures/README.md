# S7봇F (s7bot_futures) — S7 스윙의 바이낸스 USDT-M 선물 버전

현물 S7봇(`~/s7bot`)과 **같은 신호·같은 청산 규칙**을 쓰고, 거래만 USDT-M 무기한 선물에서 해요.
현물 S7봇은 그대로 두고, 이 봇은 **별도 폴더·별도 API 키·별도 상태 파일**로 따로 돌아가요.

- 롱만 해요 (숏 코드는 구조만 있고 꺼져 있어요. `allow_short: true` 면 시작을 거부해요).
- 단방향(One-way) 모드 + **격리(ISOLATED)** 마진. 매 진입 전에 API 로 설정하고 다시 읽어서 확인하고, 다르면 주문하지 않아요.
- 레버리지 기본 **1배**. `leverage` 는 **1 또는 2 만** 허용해요 (그 외 값은 시작 거부). 2배 전환은 운영자가 결정하세요.
- 기본 `dry_run: true` (모의). 실제 주문은 운영자가 config 를 바꿔야만 나가요.

차이점과 위험(2배 청산 거리, 펀딩, 수수료)은 `FUTURES_DESIGN.md` 에 정리했어요.

## 1. 선물 전용 API 키 만들기 (이 봇만 쓰는 키)

바이낸스 → 프로필 → API 관리 → **API 생성 (System generated)**. 이름 예: `s7bot-futures`.

1. **Enable Reading** ON
2. **Enable Futures** ON  ← 선물 주문에 필요
3. **Enable Spot & Margin Trading** OFF (이 봇은 현물 주문을 안 해요)
4. **Enable Withdrawals OFF** (절대 켜지 마세요)
5. **IP 제한: Restrict access to trusted IPs only → `<SERVER_IP>`**
6. 다른 봇(c4bot, 현물 S7봇, 단타봇, 단타봇F)과 **키를 같이 쓰지 마세요.** `check` 가 다른 봇 폴더의 키와 겹치면 경고해요.

※ 선물 계정이 아직 없으면 바이낸스 앱에서 USDⓈ-M 선물 계정을 먼저 열어야 해요 (퀴즈).
※ 키·시크릿은 채팅·스크린샷으로 보내지 말고, 서버에서 `set-keys` 로 직접 넣으세요 (화면에 안 보이고 `.env` 에 600 권한으로 저장돼요).

## 2. 설치 (서버, ~/s7bot_futures)

```bash
cd ~/s7bot_futures
./setup.sh                              # venv, config.json(dry_run=true), 자체 테스트, cron 등록
.venv/bin/python s7bot_futures.py import-c4   # 텔레그램 토큰/채팅방을 c4bot 에서 복사 (표시 안 함)
.venv/bin/python s7bot_futures.py set-keys    # 선물 전용 키 입력 (숨김 입력 → .env)
.venv/bin/python s7bot_futures.py check       # 연결·키 권한·계정 모드·코인별 격리/레버리지 확인
.venv/bin/python s7bot_futures.py prepare     # 한 번만: 단방향 + 단일자산 모드, 코인별 격리 + 레버리지 설정
.venv/bin/python s7bot_futures.py signal      # 오늘 신호만 계산 (주문 없음)
```

cron (setup.sh 가 등록, 표시 `# futures_s7` — 현물 `# s7bot` 줄과 안 겹쳐요):

| 시각 (KST) | 명령 | 역할 |
|---|---|---|
| 09:15 | `run` | 일봉 신호 계산 → 진입/청산 (모의면 가상 체결) |
| 09:45 | `run` | 재시도 (이미 끝났으면 아무것도 안 함) |
| 5분마다 | `tick` | 텔레그램 `/s7fstop` `/s7fresume` `/s7fstatus`, 재해 손절 체결·누락 확인 |

선물 지갑에 USDT 가 있어야 해요: 현물 지갑 → USDⓈ-M 선물 지갑으로 **이체**는 바이낸스 앱에서 직접 하세요 (봇에는 이체 권한이 없어요).

## 3. 테스트넷으로 먼저 확인 (권장)

1. https://testnet.binancefuture.com 에 로그인 → API Key 발급 (테스트넷 키는 실계정 키와 별개).
2. config.json 에서 `"testnet": true`, 그리고 실제 주문 경로를 시험할 때만 `"dry_run": false`.
3. `set-keys` 로 테스트넷 키 입력 → `check` → `prepare` → `run`.
4. 테스트넷에서 실주문을 하면 상태 파일은 `state_testnet.json` 으로 따로 저장돼요 (실계정 `state.json` 과 안 섞여요).
5. 끝나면 `"testnet": false`, `"dry_run": true` 로 돌리고, `plans/` 의 오늘 파일을 지운 뒤 **실계정 키로 다시 `set-keys`**.

## 4. 명령

| 명령 | 설명 |
|---|---|
| `run` | 계획 + 매매 (cron) |
| `tick` | 텔레그램 명령 + 재해 손절 추적 (cron) |
| `signal` | 오늘 계획만 (주문 없음) |
| `status` | 코인별 슬리브, 포지션, 누적 펀딩·수수료, 추정 청산가 |
| `check` | 연결, 키 권한(출금 OFF 확인), 계정 모드, 열린 주문/알고 주문, 키 중복 |
| `prepare` | 계정 모드·코인별 격리+레버리지 설정 (한 번) |
| `repair-journal [코인] [--all] [--apply]` | (1.2) 종료가 0 / -100% 로 잘못 적힌 청산 기록을 거래소 체결·income 으로 다시 계산. 기본은 미리보기, `--apply` 는 `backups/repair-날짜/` 에 state 백업 후 기록+슬리브 현금 수정 |
| `close 코인` | (1.3) 그 코인 포지션을 지금 시장가로 전량 종료 (봇보드 "종료" 버튼이 쓰는 명령). 비상손절 주문 먼저 취소 → 봇 수량만 reduceOnly 시장가. 배율·마진 설정은 안 건드림 |
| `stop` / `resume` | 킬 스위치. 켜져 있으면 **신규 진입만** 막고, 청산 신호와 거래소 손절은 그대로 동작 |
| `import-c4` / `set-keys` / `tgtest` / `selftest` | 설정·테스트 |

## 5. 설정 (config.json)

| 키 | 기본 | 설명 |
|---|---|---|
| `dry_run` | `true` | 모의. 실주문은 `false` (운영자가 직접 변경) |
| `testnet` | `false` | `true` 면 testnet.binancefuture.com |
| `leverage` | `1` | **1 또는 2 만**. 명목 = 슬리브 증거금 × 레버리지 |
| `capital_usdt` | `100` | 코인 6개에 나눠 슬리브(증거금) 배정 |
| `max_order_usdt` / `budget_cap_usdt` | `40` / `150` | 1회 / 전체 **증거금** 상한 |
| `max_funding_rate` | `0.0005` | 진입 시 펀딩비(8시간)가 0.05% 넘으면 그날 진입 건너뜀 |
| `disaster_stop_pct` | `5.0` | 거래소 손절 = 신호 캔들 저가 × (1 − 5%). 서버가 죽어도 거래소가 손절 |
| `maker_attempts` / `maker_wait_sec` | `2` / `60` | post-only 지정가 재시도 횟수·대기, 남으면 시장가 |
| `client_order_prefix` | `s7f_` | 이 봇 주문 식별자 |

비밀값은 `.env` (`S7F_API_KEY`, `S7F_API_SECRET`, 필요시 `S7F_TELEGRAM_TOKEN`, `S7F_TELEGRAM_CHAT_ID`) 또는 config.json. 로그·화면에 절대 안 찍혀요.

## 6. 최소 주문 금액 주의

선물은 심볼마다 최소 명목(MIN_NOTIONAL)이 있어요. 테스트넷 기준 BTC $50, ETH $20, 나머지 $5 (실계정 BTC 는 $100 로 알려져 있어요 — `check` 로 확인).
기본 설정(코인당 증거금 약 $16.7)에서는 **1배일 때 BTC·ETH 진입이 최소 금액 미달로 건너뛰어져요** (계획에 사유가 찍혀요).
2배면 ETH 는 가능($33), BTC 는 여전히 불가. 해결은 `capital_usdt` 증액 또는 코인 목록 조정 — 운영자 결정 사항이에요.

## 7. 파일

`state_dry.json` / `state_testnet.json` / `state.json`, `plans/plan_YYYY-MM-DD.json`, `logs/s7bot_futures.log`, `logs/cron.log`, `logs/tick.log`, `.env`, `STOP`.

## 1.1 변경 (수수료·펀딩 기록)

- `tick`(5분마다) 이 15분에 한 번 이 봇 키로 income 기록을 받아 **스윙 코인 것만** `income_ledger.csv` 에 쌓아요 (처음엔 최근 30일).
- `python3 s7bot_futures.py income [일수] [--no-sync] [--backfill 90]`: 스윙 코인의 일별·주별 실현(수수료 전)/수수료/펀딩/순손익.
- 거래 정산 방식(체결 내역 + 펀딩)은 그대로예요. 실패해도 매매에는 영향 없어요.

## 1.2 변경 (체결 지연 대응, 단타봇F 1.3.1 과 같은 문제)

바이낸스 체결 내역(userTrades)은 주문 직후 몇 초 늦게 보일 수 있어요. 1.1 은 그 순간 내역이 비어 있으면
진입은 "체결 없음" 오류(포지션은 생겼는데 봇 기록·비상손절 없음), 청산은 종료가 0 / -100% 로 적을 수 있었어요.

- **진입**: 체결 내역을 몇 번 다시 보고 → 안 보이면 주문 기록(평균가·체결 수량) → 포지션(진입가)으로 기록하고 비상손절을 걸어요.
  그래도 확인이 안 되면 "진입 체결 확인 중" 으로 두고 **새 주문은 안 내요**. tick(5분)이 거래소 포지션과 맞춰서
  체결됐으면 기록+비상손절, 아니면 정리하고 텔레그램으로 알려요. 주문·포지션 모두 0 으로 확인될 때만 "체결 없음".
- **청산 / 비상손절 / 앱에서 수동 정리**: 체결 내역 재시도 → 봇 주문·손절 주문의 평균가 → 그래도 없으면 "정리됨 · 체결 기록 확인 중"
  상태로 두고(새 주문 없음) tick 마다 다시 확인, 15분(3회) 뒤에는 거래소 손익 기록(REALIZED_PNL·수수료·펀딩)으로 적어요.
  **종료가 0 은 절대 적지 않아요.** 주문 기록·추정으로 적은 줄은 기록에 `src` 가 남고 텔레그램에 "(체결 내역 지연 → …)" 로 표시돼요.
- `repair-journal`: 예전 버그로 잘못 적힌 줄을 찾아 고쳐요 (미리보기 → `--apply`). 슬리브 현금도 같이 바로잡아서 다음 진입 금액이 맞아져요.
- 전략·코인·레버리지·금액 계산은 그대로예요.

## 1.3 변경 (수동 종료 명령 `close`, 봇보드 2.3.0 용)

- `python3 s7bot_futures.py close ETH`: 그 코인 슬리브 포지션을 바로 정리해요. 봇보드 2.3.0 의 "종료" 버튼이 이 명령을 실행해요.
- run/tick 과 같은 `.lock` 을 잡아요 (최대 45초 기다림). 실행 중인 회차와 겹쳐도 주문이 두 번 나가지 않아요.
- 실전: 거래소 비상손절(알고) 주문을 먼저 취소 → **봇 장부 수량만** reduceOnly 시장가로 팔아요. 앱에서 따로 산 수량은 그대로예요.
  `prepare`/배율·마진 모드 설정은 호출하지 않아요. 체결 기록은 1.2 와 같은 경로(재시도 → 주문 기록 → "정리됨 · 체결 기록 확인 중")라 **종료가 0 은 안 적어요.**
- 이미 "정리 중" 이면 새 주문을 내지 않고 기록 확인만 해요. 거래소에 포지션이 이미 없으면 "앱에서 정리" 로 기록해요.
- 포지션 없음 / 진입 확인 중 / 없는 코인이면 아무것도 안 바꾸고 오류 코드로 끝나요.
- 기록 사유는 `manual` = "봇보드/수동 종료". 텔레그램으로 결과를 알려요. 모의 모드는 모의 청산만 해요.
- 같은 날 그 코인 계획이 "매도" 여도 이미 정리된 슬리브면 주문 없이 "이미 정리된 포지션" 으로 넘어가요.
- 추후 배율(`leverage` 1/2)·금액 설정은 봇보드 설정 카드에서도 바꿀 수 있어요 (다음 신규 진입부터, 열린 포지션은 그대로).
