# 선물 봇 설계 메모 (S7봇F · 단타봇F) — 현물 버전과 무엇이 다른가

대상: `~/s7bot_futures/s7bot_futures.py`, `~/scalpbot_futures/scalpbot_futures.py`.
둘 다 현물 봇(`~/s7bot`, `~/scalpbot`)을 **수정하지 않고** 새로 만든 별도 프로그램이에요. 표준 라이브러리만 써요.

## 1. 한눈에 비교

| 항목 | 현물 S7 / 단타 | 선물 S7F / 단타F |
|---|---|---|
| 시장 | Spot | USDT-M 무기한 (PERPETUAL) |
| 방향 | 매수만 | **롱만** (숏은 코드 구조만, `SHORTS_ENABLED=False`, `allow_short:true` 면 시작 거부) |
| 레버리지 | 없음 | S7F: 1(기본) 또는 2, 그 외 시작 거부 / 단타F: **1 고정 상수** |
| 마진 | — | **격리(ISOLATED)**, 단방향(One-way), 단일자산 모드 |
| 수수료 (VIP0) | 0.1% / 0.1% | 메이커 **0.02%** / 테이커 **0.05%** |
| 보유 비용 | 없음 | **펀딩비** (8시간마다, 보통 롱이 0.01% 지불) |
| 손절 | 단타: OCO (현물) / S7: 종가 규칙만 | 거래소 **STOP_MARKET reduceOnly (Algo 주문)** — 서버가 죽어도 동작 |
| 익절 | 단타: OCO 의 지정가 | 지정가 **reduceOnly GTX(post-only)**. OCO 가 없어 tick 이 반대 주문 취소 |
| 먼지 | BNB/수수료 차감으로 남음 | 없음 (수량 그대로 청산, 수수료는 USDT) |
| API | api.binance.com /api/v3 | fapi.binance.com /fapi/v1·v2·v3, 테스트넷 testnet.binancefuture.com |

## 2. 계정·심볼 모드 (매 진입 전 확인)

- 계정 전체 설정(단방향/헤지, 단일/멀티자산)은 **봇이 몰래 바꾸지 않아요.** 다르면 `ModeError` 로 거래를 거부하고,
  `prepare` 명령을 사람이 한 번 실행해야 바꿔요 (열린 포지션이 있으면 바이낸스가 거부해요).
- 심볼 설정(격리, 레버리지)은 **진입 직전마다** 설정 → `symbolConfig`(없으면 v2 positionRisk)로 다시 읽어 확인. 다르면 주문 안 함.
  (`-4046` 이미 격리 = 정상, `-4048` 포지션이 있어 변경 불가 = 거부)
- 그 심볼에 이미 포지션이 있으면(수동 포지션 포함) 단타F 는 진입 거부. 손절은 `closePosition` 이 아니라 **내 수량 + reduceOnly** 라 남의 포지션을 건드리지 않아요.

## 3. 주문 방식

- **진입**: LIMIT `timeInForce=GTX`(post-only, 메이커 수수료 보장). 바로 체결될 가격이라 거부되면(`-5022` 또는 EXPIRED)
  - 단타F: 같은 가격의 일반 GTC 지정가로 다시 냄 (승인된 가격 그대로, 테이커가 될 수 있음).
  - S7F: 최우선 호가에 GTX 를 `maker_attempts`번(기본 2번, 각 60초) 재호가 → 남은 수량은 MARKET.
- **손절**: 2025-12-09 부터 바이낸스 선물의 조건부 주문은 **Algo Order API** 로만 받아요.
  `POST /fapi/v1/algoOrder` (`algoType=CONDITIONAL`, `type=STOP_MARKET`, `triggerPrice`, `reduceOnly=true`, `clientAlgoId`).
  조회/취소는 `GET/DELETE /fapi/v1/algoOrder?algoId=`. 구 엔드포인트(`/fapi/v1/order` 에 STOP_MARKET)는 `-4120` 으로 거부돼요.
  코드는 algoOrder 가 **HTTP 404 일 때만** 구 방식으로 대체해요 (테스트넷이 아직 구버전일 경우 대비).
  `workingType=CONTRACT_PRICE`(마지막 체결가 기준), `priceProtect=false` 기본.
- **익절(단타F)**: LIMIT GTX reduceOnly. 손절을 **먼저** 걸고 익절을 걸어요(보호 우선).
- **반대 주문 취소**: 1분 tick 이 익절 체결 → 손절 취소, 손절 발동 → 익절 취소. 둘 다 reduceOnly 라 취소가 늦어도 반대 포지션이 생기지 않아요.
- **24시간 정리(단타F)**: 손절·익절 취소 → 내 수량만 MARKET reduceOnly.
- **미체결 진입(단타F)**: 다음 회차(09:00/21:00) `run` 에서 취소. 부분 체결분은 그 수량만큼 보호 주문을 걸어요.
- **늦은 승인 보호(단타F, AERO 사례)**: 승인 순간 현재가가 손절가 이하이거나 손절가까지 `min_stop_distance_pct`(1.5%) 미만이면 거부.
- **수량 단위**: 선물 stepSize·tickSize·MIN_NOTIONAL(보통 $5, BTC 는 더 큼)을 지켜요. 단타F 는 $20 로 목표의 80% 이상 못 사면 제안 단계에서 거부.

## 4. 레버리지와 청산 거리 (S7F 2배 전환 시 꼭 읽기)

격리 롱의 대략적인 청산가 = 진입가 × (1 − 1/레버리지 + 유지증거금률 약 0.5%).

| 레버리지 | 청산까지 하락폭 | 증거금 대비 손익 (가격 −10%) |
|---|---|---|
| 1배 | 사실상 없음 (가격이 ~0 근처) | −10% |
| 2배 | **약 −49.5%** | **−20%** |

- 명목 = 슬리브 증거금 × 레버리지. 2배면 같은 $16.7 슬리브로 $33.3 어치를 사서, **오르면 2배 벌고 내리면 2배 잃어요.**
- S7F 는 진입 직후 **재해 손절**(신호 캔들 저가 × (1 − 5%))을 거래소에 걸어요. S7 신호 캔들은 몸통이 큰 양봉이라 보통 진입가 대비 −10~−20% 근처라,
  2배에서도 청산(−49.5%)보다 훨씬 먼저 손절돼요. 대신 그때 **슬리브 증거금의 20~40%** 를 잃을 수 있어요.
- 격리라서 손실은 그 코인 슬리브 증거금까지만이고, 다른 코인·지갑 잔고로 번지지 않아요.
- 펀딩비도 명목 기준이라 2배면 2배로 내요.
- 2배 전환 방법(운영자가 직접): config.json `"leverage": 2` → `check` → `prepare`(코인별 2배 설정). 포지션이 열려 있는 코인은 바이낸스가 레버리지 변경을 거부하니, 포지션이 없을 때 바꾸세요.

## 5. 수수료 (현물 대비)

| 경우 | 현물 왕복 | 선물 왕복 |
|---|---|---|
| 메이커 진입 + 메이커 청산 (단타 익절) | 0.20% | **0.04%** |
| 메이커 진입 + 테이커 청산 (손절·24시간·S7 시장가) | 0.20% | **0.07%** |
| 둘 다 테이커 | 0.20% | 0.10% |

$20 단타 기준: 현물 약 $0.04 → 선물 약 $0.008~0.014. BNB 로 수수료를 내면 10% 할인(코드는 BNB 수수료도 USDT 로 환산해서 기록).
모의(dry) 계산도 같은 요율(메이커 0.02%, 테이커 0.05%, S7F `dry_fee` 0.05%)을 써요.

## 6. 펀딩비

- 8시간마다(01:00/09:00/17:00 KST) 롱↔숏 사이에 주고받아요. 보통 +0.01%/8h → 롱이 하루 0.03% 지불.
  S7 10일 보유면 명목의 약 0.3%. 급등 코인은 0.1%/8h 이상으로 튀기도 해요.
- S7F: 진입 시 펀딩비가 `max_funding_rate`(0.05%/8h)를 넘으면 그 코인 진입을 그날 건너뛰어요.
- 단타F: 제안 메시지에 현재 펀딩비를 보여주고, 제안 시점 펀딩비를 일지(`funding_rate_at_proposal`)에 기록해요.
- 실주문: 청산 시 `/fapi/v1/income?incomeType=FUNDING_FEE` 로 실제 받은/낸 펀딩을 합산 → 손익에 포함.
  모의: 펀딩 이력(`/fapi/v1/fundingRate`)으로 추정해서 포함. `status` 와 일지에 **누적 펀딩**을 따로 보여줘요.

## 7. 손익 계산과 상태 파일 (봇보드 호환)

- 실주문 손익은 거래소의 실제 체결(`userTrades`)로 계산: 체결 수량·평균가·수수료(USDT 환산) + 펀딩. 먼지 없음.
- S7F 는 **현물과 같은 방식**으로 장부를 써요: 진입 시 `cash -= 체결금액 + 수수료`, 청산 시 `cash += 체결금액 − 수수료 + 펀딩`.
  그래서 `합계 = cash + qty × 현재가` 공식이 레버리지와 상관없이 맞아요 (2배면 cash 가 잠깐 음수가 될 수 있음 — 정상).
- 단타F 의 state/journal 필드 이름(status, fill_px, net_qty, exit_reason, pnl_usdt ...)과 진행 중 상태(sending, buy_open, unprotected, protected)는 현물과 같아요.
  일지에 열 추가: `market, side, leverage, fees_usdt, funding_usdt, entry_maker, funding_rate_at_proposal`.
- 상태 파일: `state_dry.json`(모의) / `state_testnet.json`(테스트넷 실주문) / `state.json`(실계정).

## 8. 시간·안정성

- 서명 요청마다 `/fapi/v1/time` 으로 맞춘 서버 시간 + `recvWindow`(5000ms). `-1021`(시간 범위 밖)이면 시간을 다시 맞추고 **한 번만** 재시도
  (거부된 요청이라 중복 주문 위험 없음).
- 파일 잠금으로 run/tick 이 동시에 상태 파일을 쓰지 않아요. 주문 ID 접두사: S7F `s7f_`, 단타F `scf_`.
- 키·토큰·피드 비밀값은 `.env`/config 에만 있고 로그·텔레그램·화면에 안 찍혀요 (selftest 가 확인).

## 9. 봇보드(botboard)에 필요한 변경 (아직 안 함)

지금 봇보드는 `c4`, `s7`, `scalp` 세 종류만, 폴더/파일 이름(`s7bot.py`, `scalpbot.py`)으로 설치 여부를 판단하고, 가격은 현물 API 에서 가져와요.
선물 봇을 보드에 띄우려면:
1. 새 종류 `s7f`(폴더 `~/s7bot_futures`, 파일 `s7bot_futures.py`, 로그 `logs/s7bot_futures.log`)와
   `scalpf`(`~/scalpbot_futures`, `scalpbot_futures.py`, `logs/scalpbot_futures.log`) 추가.
2. 상태 파일 읽기는 기존 S7/단타 파서를 그대로 쓸 수 있어요 (필드 동일).
3. 평가 가격은 가능하면 선물 가격(`fapi /ticker/price`) 사용 — 현물 가격으로도 대략 맞지만 약간 차이가 나요.
4. 추가 표시하면 좋은 것: 레버리지, 누적 펀딩(`funding_usdt`), 누적 수수료(`fees_usdt`), 추정 청산가.

## 10. 테스트넷에서 운영자가 확인해야 할 것 (박스에서는 바이낸스 실서버가 451 로 막혀 확인 불가)

박스에서 확인한 것: 테스트넷 **공개** API(시간, exchangeInfo 필터, 일봉, 호가, 펀딩비·이력)는 실제 응답으로 파싱까지 정상. 서명 요청은 키가 없어 미확인.

1. `check`: 키 권한 표시(실계정 키: 출금 OFF, 선물 ON), 계정 모드, `symbolConfig` 응답 필드(marginType, leverage).
2. `prepare`: 단방향/단일자산 전환, 코인별 격리·레버리지 설정 성공.
3. 진입: GTX 지정가가 걸리는지, 즉시 체결 가격에서 `-5022`(또는 EXPIRED)로 거부되고 일반 지정가로 다시 나가는지.
4. **Algo 손절**: `/fapi/v1/algoOrder` 접수, 앱의 "조건부/알고 주문" 탭에 보이는지, 가격 도달 시 발동(algoStatus FINISHED/TRIGGERED, actualOrderId) 후 봇이 익절을 취소하는지.
5. 익절 체결 → 손절 취소. 앱에서 수동 청산 → 봇이 "앱에서 정리"로 인식하고 남은 주문 취소.
6. 24시간 정리(테스트용으로 `max_hold_hours` 를 잠깐 1 로) → 시장가 reduceOnly.
7. `userTrades` 기반 손익·수수료, `income FUNDING_FEE` 펀딩 기록이 일지에 들어가는지 (펀딩 시각을 넘겨 보유).
8. 서버 시계가 틀어진 경우 `-1021` 재동기화 로그.
9. 실계정 전환 후 첫 `check` 에서 `apiRestrictions`(출금 OFF, IP 제한) 표시 확인.
