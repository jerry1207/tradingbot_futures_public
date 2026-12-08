# 단타봇F (scalpbot_futures) — 급등 단타의 바이낸스 USDT-M 선물 **1배** 버전

현물 단타봇(`~/scalpbot`)과 같은 제안 흐름(어시스턴트 피드 HMAC 서명 → 텔레그램 버튼 → 승인)을 쓰고,
거래만 USDT-M 무기한 선물 **1배 격리 롱**으로 해요. 현물 단타봇은 그대로 두고 **별도 폴더·별도 텔레그램 봇·별도 API 키**로 돌아가요.

- **레버리지 1배 고정** (코드 상수). config 에 `leverage` 가 1 이 아니면 시작 자체를 거부해요.
- 롱만 (숏 제안은 거부, `allow_short: true` 면 시작 거부).
- 단방향 + **격리**. 매 진입 직전에 격리·1배로 설정하고 다시 읽어서 확인, 다르면 주문 안 함.
- 코드 기본값: 1회 $20, 동시 최대 4건, 하루/전체 $80, 24시간 지나면 정리. 기본 `dry_run: true`.
- 현재 실전 설정(2026-11-01~): 1회 $180, 동시 최대 6건, 전체 $1,080, 하루 $1,440, 전 회차(03/09/16/21시) 자동주문(추천·보통 등급만, 회차당 최대 2건).
- 진입은 post-only 지정가(메이커 0.02%). 체결되면 **바로 거래소에 손절(STOP_MARKET reduceOnly)과 익절(지정가 reduceOnly)**을 걸어요.
  선물에는 OCO 가 없어서, 1분마다 도는 `tick` 이 한쪽이 체결되면 다른 쪽을 취소해요.

자세한 차이점은 `FUTURES_DESIGN.md`.

## 1. 선물 전용 API 키 (이 봇만 쓰는 키)

바이낸스 → API 관리 → **API 생성 (System generated)**, 이름 예: `scalpbot-futures`.

1. **Enable Reading** ON
2. **Enable Futures** ON
3. **Enable Spot & Margin Trading** OFF
4. **Enable Withdrawals OFF** (절대 켜지 마세요)
5. **IP 제한 → `<SERVER_IP>`** 만
6. 현물 단타봇·S7봇·S7봇F·c4bot 과 **다른 키**. `check` 가 겹치면 경고해요.

키는 서버에서 `set-keys` 로만 넣으세요 (숨김 입력, `.env` 600 권한). 채팅·스크린샷 금지.

## 2. 텔레그램: 새 봇이 필요해요

현물 단타봇과 같은 토큰을 쓰면 버튼 응답(getUpdates)을 서로 뺏어가서, **같은 토큰이면 시작을 거부**해요.
BotFather 에서 새 봇(예: `scalpf_bot`)을 만들고, 그 봇에게 먼저 아무 메시지나 보낸 뒤 `set-token` 으로 넣으세요.
명령: `/sfstatus` `/sfstop` `/sfresume` `/sfhelp` (현물 단타봇은 `/sc...`).

## 3. 설치 (서버, ~/scalpbot_futures)

```bash
cd ~/scalpbot_futures
./setup.sh                                        # venv, config.json(dry_run=true), 자체 테스트, cron
.venv/bin/python scalpbot_futures.py import-c4    # 채팅방 id 만 복사 (토큰은 복사 안 함)
.venv/bin/python scalpbot_futures.py set-token    # 새 BotFather 봇 토큰 (숨김 입력)
.venv/bin/python scalpbot_futures.py tgtest       # 테스트 메시지 + /sf 명령 등록
.venv/bin/python scalpbot_futures.py set-feed --copy-spot   # 현물 단타봇 피드를 같이 씀 (값 표시 안 함)
.venv/bin/python scalpbot_futures.py set-keys     # 선물 전용 키
.venv/bin/python scalpbot_futures.py check        # 연결, 키 권한, 계정 모드, 키/토큰 중복
.venv/bin/python scalpbot_futures.py prepare      # 한 번만: 단방향 + 단일자산 모드로 전환
.venv/bin/python scalpbot_futures.py scan         # 스크리너 후보만 출력 (주문·텔레그램 없음)
```

피드 선택:
- `set-feed --copy-spot`: 어시스턴트가 한 번 보내면 **현물 단타봇과 이 봇 둘 다** 제안을 받아요 (텔레그램 제안이 두 봇에서 따로 와요). 모의 비교 기간에 편해요.
  **둘 다 실주문 모드일 때 같은 제안을 양쪽에서 승인하면 두 번 사요** — 실전 전환 시 한쪽만 쓰세요.
- `set-feed --new`: 이 봇 전용 피드. 출력되는 `SCALPF_FEED_URL` / `SCALPF_FEED_SECRET` 를 어시스턴트 비밀값에 한 번만 넣고, 어시스턴트는 이 폴더의 `feed_send.py` 로 보내요.

cron (표시 `# futures_scalp` — 현물 `# scalpbot` 줄과 안 겹쳐요):

| 시각 (KST) | 명령 | 역할 |
|---|---|---|
| 03:00, 09:00, 16:00, 21:00 (1.2) | `run` | 지난 회차 미체결 진입 취소, 제안 확인/스크리너, 버튼 전송 |
| 각 회차 :10 | `run` | 재시도 |
| 각 회차 :45 | `watchdog` | 어시스턴트 제안이 안 오면 알림 + 스크리너 대체 (스크리너 제안은 항상 버튼) |
| 1분마다 | `tick` | 버튼·명령 처리, 체결 확인 → 손절/익절 걸기, 한쪽 체결 시 반대쪽 취소, 24시간 정리 |

선물 지갑 이체(현물 → USDⓈ-M)는 바이낸스 앱에서 직접 하세요.

## 4. 테스트넷 먼저 (권장)

1. https://testnet.binancefuture.com → API Key 발급.
2. config.json: `"testnet": true`, 실주문 경로 시험 때만 `"dry_run": false`.
3. `set-keys`(테스트넷 키) → `check` → `prepare` → `run --now` → 버튼 승인 → `tick` 로그 확인.
4. 테스트넷 실주문 상태는 `state_testnet.json` / `journal_testnet.csv` 로 따로 저장돼요.
5. 끝나면 `"testnet": false`, `"dry_run": true` 로 돌리고 실계정 키로 다시 `set-keys`.

## 5. 명령

| 명령 | 설명 |
|---|---|
| `run [--now]` / `tick` / `watchdog` | cron 용 |
| `scan` | 후보만 출력 |
| `status` | 제안·진행 중·예산·누적 수수료·누적 펀딩 |
| `journal` | 일지 CSV 다시 쓰기 (수수료·펀딩·수수료 전 손익 열 포함) |
| `income [일수] [--no-sync] [--backfill N]` | (1.3) 거래소 기준 실현/수수료/펀딩/순손익, 일별·주별, 봇별 |
| `repair-journal [코인] [--all] [--apply]` | (1.3.1) 종료가 0 / -100% 로 잘못 적힌 거래를 거래소 기록으로 다시 계산 (기본 미리보기, `--apply` 는 백업 후 적용) |
| `check` / `prepare` | 점검 / 계정 모드 1회 설정 |
| `close pid\|코인` | (1.4) 그 거래를 지금 정리 (봇보드 "종료" 버튼이 쓰는 명령). pid 권장, 코인은 진행 중 거래가 하나일 때만. 손절·익절 취소 → 봇 수량만 reduceOnly 시장가. 미체결 진입이면 주문 취소 |
| `order pid preview\|set\|cancel-entry\|cancel-tp\|cancel-sl [--tp 가격] [--sl 가격]` | (1.5) 주문 관리 (봇보드 "관리" 창이 쓰는 명령). preview 는 읽기만. 손절 = 새로 건 뒤 옛것 취소, 익절 = 옛것 취소 후 새로. 롱 전용 검사·호가 단위·1.3R 경고. 수정 기록은 상태 `edits` + 일지 `manual_edit` 열 |
| `order-sync` | (1.5) 바이낸스 주문 vs 봇 기록 비교를 지금 실행 (tick 이 1분마다 `order_sync.json` 에 기록, 봇보드 ⚠️) |
| `stop` / `resume` | 킬 스위치. stop 은 미체결 진입을 취소, 손절·익절은 유지 |
| `auto [on\|off]` | (1.2) 03시 자동주문 상태 보기 / 켜기 / 끄기 (config.json 의 `auto_enabled` 만 바꿈). 텔레그램 `/autoon` `/autooff` 도 같아요 |
| `balance-json` | (1.6) 선물 지갑 사용 가능·마진 잔고와 단타 진행 중 금액을 JSON 한 줄로 출력 (읽기 전용, 봇보드 설정 저장 때 보유금 확인용) |
| `snapshot` | (1.1.2) 계좌 스냅샷을 바로 한 번 써요 (봇보드 자산 카드용). 평소엔 `tick` 이 5분마다 자동으로 써요 |
| `import-c4` `set-token` `set-keys` `set-feed` `tgtest` `selftest` | 설정·테스트 |

## 6. 설정 (config.json)

| 키 | 기본 | 설명 |
|---|---|---|
| `dry_run` | `true` | 모의 (실주문은 운영자가 직접 `false`) |
| `testnet` | `false` | 테스트넷 |
| `leverage` | `1` | **1 만 허용** |
| `per_trade_usdt` / `max_open_trades` | `20` / `4` | 1회 금액 / 동시 건수 |
| `daily_budget_usdt` / `total_cap_usdt` | `80` / `80` | 하루 / 동시 투입 상한 |
| `max_hold_hours` | `24` | 체결 후 이 시간이 지나면 손절·익절 취소 → 시장가 reduceOnly 정리 |
| `min_stop_distance_pct` | `1.5` | 늦은 승인 보호: 현재가가 손절가 1.5% 이내이거나 이미 아래면 승인 거부 (AERO 사례). 단 `wait_for_entry=true` 이고 현재가가 진입가보다 위면 거부 대신 진입가 대기 |
| `wait_for_entry` | `true` | (1.1) 승인 때 현재가가 진입가보다 위(익절가 위 포함)여도 건너뛰지 않고 진입가에 post-only 지정가를 걸어 두고 기다려요. 제안 유효시간(`run_hours` 의 다음 회차)까지 안 걸리면 자동 취소 + 텔레그램 알림. 일지 `wait_reason`(above_tp/near_stop)·`wait_status`(waiting/waited_fill/expired/stopped)·`approval_px`. `false` 로 바꾸면 예전처럼 건너뜀 |
| `run_hours` | `[3, 9, 16, 21]` | (1.2) 회차 시각(KST). 제안·대기 진입은 다음 회차에 만료. cron 시각과 맞춰야 해요 (회차 사이 2시간 이상) |
| `auto_enabled` | `true` | (1.2) `auto` 표시가 붙은 피코 제안을 `auto_hours` 회차에 버튼 없이 바로 주문. `false` 면 평소처럼 롱/패스 버튼 |
| `auto_hours` | `[3]` | (1.2) 자동주문을 허용하는 회차. 2026-11-01부터 서버 설정은 `[3,9,16,21]`(전 회차). 목록에 없는 회차의 auto 제안은 버튼으로 와요 |
| `auto_max_per_run` | `2` | (1.2) 회차당 자동주문 최대 건수. 넘는 제안은 주문 안 하고 알림만 (가상 결과는 일지에 기록) |
| `entry_post_only` | `true` | post-only 진입. 즉시 체결될 가격이면 일반 지정가로 다시 냄 |
| `client_order_prefix` | `scf_` | 이 봇 주문 식별자 |
| `daily_loss_guard` / `daily_loss_limit_usdt` | `true` / `40` | (1.7) 오늘(KST) 단타 실현 순손익(수수료·펀딩 포함, 봇 기록)이 `-40` 이하면 그날 남은 시간 새 진입(자동주문·롱 버튼) 금지. 텔레그램 알림 하루 1번, 다음 날 0시 자동 해제 |
| `btc_guard` | `true` | (1.7·1.7.1) BTC 급락 가드. 발동 조건은 아래 두 줄. 발동되면 래치를 잡고, 되돌림이 확인될 때까지 새 진입 금지. 켜질 때·풀릴 때 텔레그램 알림 |
| `btc_guard_24h_pct` / `btc_guard_1h_pct` / `btc_guard_lookback_h` | `-8` / `-5` / `6` | (1.7) 발동: BTCUSDT 24시간 변화율 ≤ -8%, 또는 최근 6시간 안 1시간봉(종가 대비 종가) ≤ -5%. 공개 1h 캔들, 5분 캐시 |
| `btc_guard_rebound_pct` / `btc_guard_nolow_h` / `btc_guard_green_n` | `3` / `2` / `2` | (1.7.1) 재개: 저점 대비 +3% 이상, 최근 2시간 신저점 없음, 직전 마감 1시간 양봉 2개. 세 가지를 모두 만족하고 발동 조건도 꺼져 있어야 풀림 |
| `btc_guard_max_h` | `48` | (1.7.1) 래치가 이 시간(시간) 지나도 되돌림이 없으면 텔레그램으로 한 번만 알림. 자동으로 풀지 않아요. `0` 이면 알림 없음 |
| `fallback_buttons` | `true` | (1.7) 피드 미수신 회차(:45)에 규칙 스크리너 대체 버튼을 보낼지. `false` 면 "피드 미수신 N회차째" 경고만 |
| `real_fills` | `true` | (1.7) 실전 체결 대조 `real_trades.csv` 를 tick 이 30분마다 갱신 (실전 모드만, 읽기 전용 API) |

비밀값은 `.env` (`SF_API_KEY`, `SF_API_SECRET`, `SF_TELEGRAM_TOKEN`, `SF_TELEGRAM_CHAT_ID`) 또는 config.json. 로그·화면에 안 찍혀요.

선물은 수량 단위(stepSize)가 거친 코인이 있어요 (예: 가격 $200 대인데 0.1개 단위). $20 로 목표의 80% 이상을 살 수 없으면 제안 단계에서 사유와 함께 거부해요.

## 7. 파일

`state_dry.json` / `state_testnet.json` / `state.json`, `journal_dry.csv` / `journal_testnet.csv` / `journal.csv`,
`logs/scalpbot_futures.log`, `logs/cron.log`, `logs/tick.log`, `.env`, `STOP`,
(1.1.2) `account_snapshot.json`, `account_history.csv` (봇보드 자산 카드용, 키·비밀값 없음),
(1.7) `real_trades.csv`, `real_trades.json` (실전 체결 대조, 키·비밀값 없음).

## 1.1.1 변경 (10/26 LIGHT 사례)
- 포지션이 0인데 봇이 직접 정리한 게 아니면, 바로 "봇 밖에서 정리"로 판단하지 않고 거래소 데이터로 원인을 확인해요.
  확인 순서: 손절 algo 주문의 actualOrderId·체결 내역 → algoStatus → 익절 주문 체결 → 체결 내역 지연이면 최대 3분 대기
  → 평균 매도가가 손절가 +0.5% 이내면 손절로 판단. 그래도 아니면 그때 "봇 밖에서 정리".
- 거래가 끝날 때마다 그 거래의 남은 scf_ 주문(지정가·algo)을 거래소에서 다시 찾아 취소해요.
- `python3 scalpbot_futures.py reclassify [코인]` : 이미 closed_outside 로 기록된 실전 거래를 거래소 기준으로 다시 판정하고
  남은 주문을 취소한 뒤 일지를 다시 써요. 손익 숫자는 원래 거래소 체결 기준이라 그대로예요.

## 1.1.2 변경 (봇보드 자산 카드용 계좌 스냅샷)
- 1분마다 도는 `tick` 이 **5분에 한 번** 거래소 선물 계좌 합계(`/fapi/v3/account`, 안 되면 v2)를 읽어
  `account_snapshot.json` 에 쓰고 `account_history.csv` 에 한 줄 추가해요 (약 60일치만 보관, 하루 한 번 정리).
  항목: 지갑 잔고(totalWalletBalance), 미실현 손익, 마진 잔고(=총 자산), 사용 가능 잔고, 시각.
- 숫자는 **계좌 전체**예요. 스윙F 와 단타F 가 같은 선물 지갑을 쓰니까 두 봇 + 수동 거래가 모두 들어가요.
- 입금·출금·현물↔선물 이체(`/fapi/v1/income` TRANSFER)는 **1시간마다**, 그리고 지갑 잔고가 갑자기 $1·2% 넘게 바뀌면 바로 확인해서
  `transfers.net` 에 더해요. 봇보드는 "자산 변화 − 순이체" 로 손익을 계산해요 (바이낸스 앱 방식). 첫 스냅샷 전의 이체는 안 세요.
- 모의(`dry_run`)여도 키가 있으면 잔고 조회는 해요 (읽기만, 주문 없음). 테스트넷이거나 키가 없으면 안 써요.
- 조회가 실패해도 tick(제안·승인·손절 관리)은 그대로 돌아요. 같은 오류는 로그에 한 번만 (6시간마다 다시) 남기고, 스냅샷 파일에는
  이전 숫자와 `error` 를 남겨요. 파일에는 키·비밀값·텔레그램 정보가 없어요.
- 바로 확인: `cd ~/scalpbot_futures && .venv/bin/python scalpbot_futures.py snapshot`

## 1.2.0 변경 (하루 4회차 + 03시 자동주문)
- 회차가 하루 4번(03/09/16/21시 KST, `run_hours`)이 돼요. 제안과 미체결 진입(대기 포함)은 **다음 회차**에 취소돼요
  (03시 → 09시, 09시 → 16시, 16시 → 21시, 21시 → 다음날 03시). 만료 알림은 그대로예요.
- 피코가 `feed_send.py proposal ... --auto` 로 보낸 제안(서명된 payload 에 `"auto": true`)이 03시 회차(`auto_hours`)에 오고
  `auto_enabled=true` 면 롱 버튼을 누른 것과 똑같이 주문해요: 1배 격리 롱, 1회 금액(`per_trade_usdt`), post-only 진입, 대기 진입(wait_for_entry),
  체결 후 손절·익절. 하루/전체($80)/동시 4건 한도, 늦은 승인 보호, 손절가 이하 거부, 킬 스위치가 모두 그대로 적용돼요.
- 회차당 최대 `auto_max_per_run`(2)건. 못 들어간 제안은 "🤖 자동주문 건너뜀 + 사유" 알림만 오고 일지에 `decision=skipped` 로 남아요.
- `auto_enabled=false`(`/autooff`) 이거나 03시가 아닌 회차의 auto 제안은 평소처럼 롱/패스 버튼으로 와요.
- 일지에 `auto` 열: `auto`(자동주문됨) · `skipped`(자동 회차였지만 건너뜀) · `fallback`(auto 요청 → 버튼으로 받음) · 빈칸(일반 승인 흐름).
  `status` 와 `/sfstatus` 에 자동주문 상태 줄과 `[assistant·auto]` 요약이 따로 나와요.
- cron 은 update.sh 가 안 바꿔요. 03·16시 `run`/`watchdog` 줄은 직접 추가해야 해요 (`crontab -e` 에서 `9,21` → `3,9,16,21`).
  만료·자동주문 자체는 1분 tick 이 처리해서 cron 을 안 바꿔도 동작하지만, 제안이 안 왔을 때 알림/스크리너 대체(watchdog)는 cron 이 필요해요.

## 1.3.0 변경 (수수료·펀딩비까지 뺀 정확한 손익)

- 1분 `tick` 이 **15분에 한 번** 바이낸스 선물 income 기록(`/fapi/v1/income`, 읽기 전용)을 받아
  `income_ledger.csv` 에 쌓아요 (처음엔 최근 30일치, 이후 겹치게 받아서 중복 제거). 실현손익(수수료 전)·거래 수수료·펀딩비·기타가 다 들어가요.
  `income_sync.json` 에 마지막 동기화 시각/오류가 남아요. 실패해도 거래에는 영향 없어요 (로그에 한 번만 남김).
- 스윙F 와 같은 선물 지갑이라 계좌 전체 기록을 받고, 봇보드/`income` 이 나눠요: 스윙 코인(현재 ETH/SOL) → 스윙,
  단타 실거래 시간대(주문 1분 전 ~ 종료 15분 후)의 그 코인 → 단타, 둘 다면 "겹침"(경고), 그 밖의 코인 → 기타(앱에서 직접 한 거래 등). 입금·이체는 손익이 아니에요.
- `income [일수] [--no-sync] [--backfill 일수]`: 일별(기본 7일)·주별(월요일 시작) 실현/수수료/펀딩/순손익을 봇별로 출력.
  처음 한 번 `income --backfill 90` 하면 바이낸스가 보관하는 최대 3개월치를 받아요.
- 일지 CSV 맨 끝에 `gross_usdt` (수수료·펀딩 빼기 전 손익) 열 추가. `pnl_usdt` 는 지금처럼 순손익이에요.

## 1.3.1 변경 (24시간 정리 손익 -100% 버그 수정)

- **원인**: 24시간 정리(시장가 매도) 직후 바로 바이낸스 체결 내역(userTrades)을 읽었는데, 그 목록은 몇 초 늦게 갱신돼요.
  매도 체결이 아직 안 보이니 "판 돈 0" 으로 계산돼서 종료가 0, 손익 -$20(-100%) 으로 적혔어요 (예: LAB 10/29). 실제 거래는 정상이었어요.
- **수정**: 정리 후 체결을 몇 번 다시 읽고, 그래도 없으면 봇이 낸 정리 주문 자체의 평균 체결가(avgPrice)로 계산해요.
  그것도 안 되면 거래를 "closing"(정리됨·체결 기록 확인 중) 으로 두고 1분마다 다시 확인, 10분 지나면 거래소 손익 기록(REALIZED_PNL·수수료·펀딩)으로 계산해요.
  **종료가 0 은 절대 안 적어요.** 손절·익절·앱 수동 정리 감지도 같은 경로라 같이 고쳐졌어요.
- 새 명령 `repair-journal [코인] [--all] [--apply]`: 이미 잘못 적힌 거래(종료가 0, 판 수량 0, -90% 이하)를 거래소 체결 내역 → income 기록 순으로 다시 계산.
  기본은 **미리보기**(아무것도 안 바꿈). `--apply` 를 붙이면 `backups/repair-날짜시각/` 에 state.json·journal.csv 를 먼저 복사한 뒤 고쳐요.
  `--all` 은 모든 종료 거래를 거래소와 비교해서 $0.05 넘게 다른 것도 고쳐요.

## 1.3.2 변경 (그림자 C: 봇 자체 규칙 스크리너 기록, 주문 없음)

- 11/2~11/15 "단타 3파전" 비교용. A = 피코 제안 + 익절 1.3배(실주문), B = 같은 제안 + ATR 익절(그림자, 박스 `atr_eval.py`),
  **C = 이 봇의 규칙 스크리너**(피코 제안이 안 올 때 watchdog 이 쓰는 그 스크리너, `screen()`)를 회차마다 그림자로 기록.
- 어시스턴트 모드에서 각 회차 `run`(03/09/16/21:00 cron)이 실거래 처리를 다 끝내고 잠금을 푼 **뒤에** 스크리너를 한 번 더 돌려
  `shadow_fallback.csv` 에만 적어요 (모의 `shadow_fallback_dry.csv`, 테스트넷 `shadow_fallback_testnet.csv`). 회차당 한 번 (:10 재시도는 건너뜀).
  후보가 없으면 coin `-` / result `none` 한 줄.
- 진입·손절은 스크리너 그대로, 익절 `tp` = 진입 + 1.3 × 손절폭 (피코 실주문과 같은 규칙, `shadow_tp_mult`). 스크리너 원래 익절(1.25 ATR)은 `tp_native` 로 따로 비교.
  등급(추천/보통/비추천)은 박스 grade.py 와 같은 규칙(거래량 4배+ +1, 4h RSI>65 −1, 1h 추세 up 아님 −1)으로 `grade`·`score`, `rsi1h`·`rsi4h`·`tr1h`·`vol_x` 도 같이 기록.
  `also_feed=Y` = 같은 회차에 피코도 같은 코인을 제안.
- 결과: 가상 결과와 같은 방식(5분봉, 유효시간까지 진입가 지정가 체결, 같은 봉이면 손절 우선, 24시간 시간 정리), 수수료 왕복 0.1%(`shadow_fee_pct`).
  매 `run` 때 자동 갱신, 바로 보려면 `shadow-eval` (요약) / `shadow-eval --csv` (요약 + CSV 전체).
- **절대 주문하지 않고 텔레그램도 보내지 않아요.** 상태 파일은 복사본만 읽고 저장하지 않아요. 오류가 나도 로그만 남기고 실거래 회차에 영향 없어요.
  끄기: config 에 `"shadow_fallback": false`. 기본값이 켜짐이라 **config 를 바꿀 필요 없어요.**
- 스크리너는 이미 단타로 보유 중인 코인·스윙 코인·제외 코인은 원래처럼 건너뛰고, 1h RSI>75(`max_rsi_1h`)는 탈락시켜요.

## 1.4.0 변경 (수동 종료 명령 `close`, 봇보드 2.3.0 용)

- `python3 scalpbot_futures.py close <pid>` (또는 진행 중 거래가 하나뿐인 코인 이름): 그 거래를 바로 정리해요. 봇보드 2.3.0 의 "종료" 버튼이 이 명령을 실행해요.
  같은 코인 거래가 여러 개면 코인으로는 거부하고 pid 목록을 보여 줘요.
- run/tick 과 같은 `.lock` 을 잡아요 (최대 45초). 주문 보내는 중(`sending`)이면 거부, 이미 정리 중(`closing`)이면 새 주문 없이 기록 확인만 해요.
- 체결된 거래: 손절(알고)·익절 주문을 먼저 취소 → 익절 체결분을 빼고 **봇 수량만** reduceOnly 시장가. 손절이 이미 발동했으면 손절로 기록.
  거래소에 수량이 없으면 "앱에서 정리". 미체결 진입 주문이면 취소 (그사이 체결분은 시장가로 정리).
- `prepare`/배율 설정은 호출하지 않아요. **1배 고정** 그대로. 종료가 0 은 안 적어요 (1.3.1 과 같은 기록 경로).
- 일지 사유 `manual` = "봇보드/수동 종료". 텔레그램으로 결과를 알려요. 모의 모드는 모의 종료만 해요.
- `per_trade_usdt`·`daily_budget_usdt`·`total_cap_usdt`·`max_open_trades` 는 봇보드 설정 카드에서도 바꿀 수 있어요 (다음 신규 진입부터).

## 1.7.1 변경 (BTC 급락 가드 되돌림 확인 후 재개)

- **발동 조건은 1.7.0과 같아요.** BTCUSDT 24시간 ≤ -8% 이거나 최근 6시간 안 1시간봉 ≤ -5% 이면 가드가 켜져요.
  켜지는 순간 상태 파일에 래치(`btc_on`)와 저점(`crash_low`, 발동 이후 최저가, 더 낮아지면 갱신)을 저장해서 재시작해도 유지돼요.
- **풀리는 조건이 바뀌었어요.** 24시간/1시간 급락 숫자만 좋아졌다고 바로 풀지 않아요. 아래를 **모두** 만족하고, 그 순간에도 발동 조건이 꺼져 있어야 재개해요.
  1) 현재가 ≥ 저점 × (1 + `btc_guard_rebound_pct`/100) (기본 +3%)
  2) 최근 `btc_guard_nolow_h`시간(기본 2시간) 동안 신저점 없음
  3) 직전 마감된 1시간봉 `btc_guard_green_n`개(기본 2개)가 모두 양봉(종가 > 시가). 진행 중인 봉은 세지 않아요.
- 발동 조건이 아직 참이면 되돌림 숫자가 좋아 보여도 래치를 유지해요.
- `btc_guard_max_h`(기본 48, 0이면 알림 없음): 이 시간이 지나도 되돌림이 안 되면 텔레그램으로 **한 번만** 알려요. 자동으로 풀지는 않아요.
- 시세가 30분 이상 안 오면 새 발동도 해제도 하지 않아요. 이미 래치된 상태는 유지하고 로그만 남겨요.
- `/sfstatus` 🛡 줄과 `guards` 명령에 저점, 대비 %, 양봉 개수, 아직 부족한 조건이 보여요.
- 알림: 발동 시 `⛔ BTC 급락 가드 발동 …`, 해제 시 `✅ 되돌림 확인, 진입 재개: 저점 $X 대비 +Y%`.

## 1.7.0 변경 (서버 안전장치 · 피드 미수신 알림 · 실전 체결 대조, 봇보드 2.9.0 용)

- **하루 손실 한도** (`daily_loss_guard`, `daily_loss_limit_usdt`=40): 오늘(KST 0시부터) 종료된 단타 거래의 실현 순손익 합계가 -$40 이하이면
  그날 남은 시간 동안 새 진입을 막아요. 자동주문과 롱 버튼 둘 다 `on_buy` 에서 막히고, 이유는 `주문 안 함 → 🛡 안전장치: …` 로 남아요.
  텔레그램 알림은 하루 1번. 이미 잡은 포지션의 손절/익절과 걸려 있는 미체결 진입 주문은 건드리지 않아요 (미체결까지 취소하려면 `/sfstop`).
- **BTC 급락 가드** (`btc_guard`): BTCUSDT 24시간 ≤ -8% 이거나 최근 6시간 안 1시간봉 ≤ -5% 면 새 진입을 막아요. 켜질 때와 풀릴 때 한 번씩 알림. (1.7.1부터는 숫자가 풀려도 되돌림이 확인될 때까지 래치를 유지해요.)
  시세는 공개 1h 캔들(5분 캐시). 조회가 실패하면 직전 값을 30분까지 쓰고, 그보다 오래되면 "확인 안 됨"으로 보고 막지 않아요(해제 알림도 안 보냄).
- **피드 미수신 알림**: :45 watchdog 이 그 회차 서명 피드를 못 받으면 `⚠️ 피드 미수신 N회차째` 를 보내요 (연속 회차 수, 피드가 오면 0으로).
  2회차 이상이면 피드 설정 확인 안내를 덧붙여요. `fallback_buttons=false` 면 대체 버튼 없이 경고만. 킬 스위치·안전장치가 켜져 있어도 버튼을 안 보내요.
- **실전 체결 대조** `real_trades.csv`: 실전 거래마다 `/fapi/v1/userTrades`(봇의 scf_ 진입 주문 체결 + 그 포지션의 매도 체결)와 FUNDING_FEE 로
  진입/청산 시각·가격, 사유(tp/sl/timeout/manual), 수량, 수수료 전 손익(realizedPnl), 수수료, 펀딩, 순손익 $·%, 봇 기록과의 차이를 적어요.
  종료된 거래는 한 번만 조회해서 `real_trades.json` 에 캐시하고, 한 번에 최대 12건씩(밀리면 2분 뒤 다음 묶음) tick 이 30분마다 돌려요.
  미체결·진행 중 거래도 상태 행으로 남아요 (missed fill 비교용). 상태 파일은 바꾸지 않아요. 두 파일 모두 `.gitignore`·`update.sh` 보호 대상.
- 새 명령: `guards` (안전장치 상태, 읽기 전용), `real-sync [--all]` (지금 대조). `/sfstatus` 에 안전장치·피드 미수신 줄이 추가돼요.

## 1.6.0 변경 (보유금 가드, 봇보드 2.7.0 용)

- 주문 직전(버튼 승인·자동주문 모두) 실전 모드에서 선물 지갑 `availableBalance` 를 읽어서 `새 주문 × 1.01` 보다 적으면 **주문하지 않아요**.
  진행 중·미체결 단타 금액은 바이낸스가 이미 증거금으로 잡아 둔 상태라, 이 조건이 곧 "진행 중 + 대기 + 새 주문 > 보유금" 이에요.
  이유(`보유금 초과: 사용 가능 $… < 필요 $… (진행 중 단타 N건 $… + 새 주문 $…)`)는 로그와 응답(자동주문이면 건너뜀 알림)에 남아요.
  잔고 조회가 실패해도 주문하지 않아요. 모의 모드는 확인하지 않아요. 기존의 일/전체/동시 한도 검사는 그대로 먼저 해요.
- `balance-json`: 봇보드가 설정 저장 때 쓰는 읽기 전용 명령. 키는 출력하지 않아요.
- 배율 1배 고정·롱 전용은 그대로.
