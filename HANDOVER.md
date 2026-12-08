# 인수인계 문서: 코인 자동매매 프로젝트 (선물 1배)

> **기준 시각: 2026-11-01 (일) 19:55 KST.** 2026-10-18의 현물 시절 초안은 `HANDOVER_old_20261018_spot.md`로 옮겨 뒀어요. 그 문서의 c4봇, 현물 S7봇, 현물 단타봇 내용은 **지금은 운영하지 않는** 옛 구조예요.
> 이 문서에는 비밀값이 없어요. API 키, 시크릿, 텔레그램 토큰, chat_id, 피드 주소와 피드 비밀키, SSH 키, GitHub 토큰은 적지 않았고 앞으로도 적지 마세요.
> 표기: **[확인됨]**은 서버 출력이나 코드로 확인한 것이고, **[미확인]**은 기억이나 계획에만 있고 이번에 직접 확인하지 못한 거예요.
> 함께 볼 파일(어시스턴트 박스 `/workspace`): `risk_check.md`(10/18 현물 기준이라 수치는 옛날 것), `backtest_longshort/REPORT.md`, `backtest_longshort/results/sensitivity.txt`, `server_records/scalp_live_summary_20261101.md`, `crypto-watcher/scalp/analysis/REPORT.md`, `tradingbot-futures/` (코드 원본).

## 0. 다른 AI에게 줄 첫 메시지 (복사해서 붙여 넣기)
```
너는 내 바이낸스 USDT-M 선물(1배) 자동매매 봇 운영을 돕는 조수야. 첨부한 HANDOVER.md를 먼저 끝까지 읽어.
규칙:
(1) 단타 봇은 항상 1배 격리 롱만. 스윙 봇은 기본 1배이고, 검토를 거친 뒤에만 최대 2배까지. 현물에서 레버리지·마진은 절대 쓰지 않는다. 숏은 꺼 둔다.
(2) API 키, 시크릿, 텔레그램 토큰, chat_id, 피드 주소·비밀키, SSH 키를 채팅으로 달라고 하지 않는다. 내가 실수로 붙여 넣으면 즉시 폐기하고 새로 만들라고 말한다. 비밀값은 서버에서 set-keys / set-token / set-feed로만 넣는다.
(3) 바이낸스 키는 거래 전용(선물만), 출금 OFF, IP 제한(서버 IP만), 프로그램마다 다른 키.
(4) 너는 바이낸스에 직접 주문하지 않고, 서버 설정도 직접 바꾸지 않는다. 서버 명령은 내가 직접 실행한다. 바꾸기 전에 무엇이 바뀌는지 먼저 설명한다.
(5) 금액·한도·자동주문 변경은 내가 결정한다. 실제 주문 기준은 정해 둔 검증 기간(아래 5장) 동안 바꾸지 않고, 다른 기준은 기록(섀도)으로만 비교한다.
(6) 수익을 보장하는 말은 하지 않는다. 숫자는 서버 기록·백테스트에서 확인된 것만 말하고, 같은 데이터로 여러 조건을 고른 결과는 과최적화 가능성을 같이 말한다.
```

## 1. 목표
- **단기 목표:** 봇 수익으로 **월 100만 원(약 $750)**의 기초 생활비를 해결해요. 생활비 부담을 0으로 만드는 게 봇의 현실적인 역할이에요.
- **장기 목표:** 파이어족(최종 20~30억 원). 봇만으로 수억 원 이상은 현실적이지 않다는 데 합의했어요. 단타 봇은 거래량 작은 알트코인을 사기 때문에 금액이 커지면 체결이 어려워져요.
- **경로:** 1단계는 검증 뒤 약 1,000만 원으로 시작해서 봇 수익을 재투자하며 **약 5,000만 원까지** 키우는 거예요(월 100만 원에는 약 3,000만 원 이상 필요). 2단계부터는 봇 수익을 생활비로 꺼내 쓰고, 월급은 장기자산(지수 ETF, 채권, 금, 리츠, 현금성 자산, 소량 BTC)에 넣어요. 절세 계좌(연금저축, IRP, ISA)를 활용해요. 일반 주식은 기존 증권 계좌를 그대로 써요.
- **현실 점검(11/01):** 1주일 실거래 기준 거래당 순 +0.12%, 회당 $180이면 월 약 $25 안팎이에요. 그래서 11~12월은 **금액을 키우는 달이 아니라 수익률을 검증하는 달**이에요. 운영자는 검증이 끝날 때까지 여유 자금을 별도로 모아 두고, 성적이 확인되면 한 번에 옮기기로 했어요.

## 2. 전체 구조
| 항목 | 내용 |
|---|---|
| 서버 | 클라우드 서버. 호스트 이름 `<SERVER_HOST>`, 사용자 `ubuntu`, 고정 공인 IP `<SERVER_IP>` (바이낸스 키 IP 제한에 쓰는 주소) |
| 접속 | `ssh ubuntu@<SERVER_HOST>`로 접속해요. 공인 IP 접속은 운영자 PC의 SSH 키로 해요 (키 파일 내용은 절대 공유 금지) |
| 서버 시간대 | Asia/Seoul. cron은 `CRON_TZ=Asia/Seoul` |
| 거래소 계좌 | 바이낸스 USDT-M 선물 지갑 하나를 두 봇이 같이 써요. 단방향 + 단일자산 모드, 진입 때마다 코인별 격리 1배로 맞추고 다시 읽어 확인해요 [확인됨: check 출력] |

### 2-1. 운영 중인 봇 (둘 다 실전 `dry_run=false`)
| 봇 | 서버 폴더 | 역할 | cron (KST) |
|---|---|---|---|
| **단타F** `scalpbot_futures.py` (코드 1.3.1-futures-exitfix [서버 버전 미확인]) | `~/scalpbot_futures` | 어시스턴트가 보낸 급등 코인 제안을 받아 1배 격리 롱으로 진입하고, 거래소에 손절(STOP_MARKET reduceOnly, algo)과 익절(지정가 reduceOnly)을 바로 걸어요. 한쪽이 체결되면 1분 tick이 반대쪽을 취소해요. 24시간이 지나면 시장가로 정리해요 | 03/09/16/21시 `run`, 각 :10 재시도, :45 `watchdog`, 1분마다 `tick` (표시 `# futures_scalp`) [기억 기준, `crontab -l`로 확인] |
| **스윙F (S7F)** `s7bot_futures.py` (코드 1.2-futures-fillfix [서버 버전 미확인]) | `~/s7bot_futures` | 일봉 돌파 스윙. 09:00 일봉 마감 뒤 신호를 보고 1배 롱 진입, 거래소 비상손절(신호봉 저가 -5%)을 걸어요 | 09:15 `run`, 09:45 재시도, 5분마다 `tick` (표시 `# futures_s7`) [기억 기준] |
| **봇보드** `botboard.py` (2.2.2-futures, 저장소 코드 2.3.0-futures [미배포]) | `~/botboard` | 대시보드. 요약, 스윙F, 단타F 탭과 계좌 자산 카드, 거래소 기준 순손익(펀딩·수수료 포함)을 보여 줘요. 2.3.0부터 설정 카드(스윙 추후 배율 1/2·금액, 단타 금액·한도, 다음 신규 진입부터)와 포지션 "종료" 버튼(봇 `close` 명령 실행, 기록 `~/botboard/actions.log`)이 있어요 | systemd 사용자 서비스 `botboard`. 접속은 `http://<SERVER_HOST>:8080` |

- **옛 현물 봇** `~/c4bot`, `~/s7bot`, `~/scalpbot`: cron 9줄이 모두 `#OFF`로 꺼져 있어요. 폴더는 남아 있어요(단타F가 `set-feed --copy-spot`으로 현물 단타봇 피드 설정을 복사해 썼고, 제외 코인 계산에서도 이 폴더들을 읽어요). 폴더 백업 후 삭제와 현물용 API 키 3개 삭제는 **아직 안 했어요** [미확인: 실제 삭제 여부].
- 업데이트 이력: `~/tradingbot-futures/update.sh`가 GitHub 저장소 `<OWNER>/tradingbot_futures_public`에서 코드만 받아요(읽기 전용 배포 키). `config.json`, `.env`, `state*.json`, 일지 CSV, `logs/`는 건드리지 않아요.

### 2-2. 텔레그램
- 단타F: 전용 봇 `@scalp_futures_bot` [확인됨: check 출력]. 명령은 `/sfstatus` `/sfstop` `/sfresume` `/sfhelp` `/autoon` `/autooff`이에요.
- 스윙F: 자기 텔레그램 설정을 써요(c4봇과 공유=False) [확인됨]. 봇 이름은 [미확인]이에요. 명령은 `/s7fstatus` `/s7fstop` `/s7fresume`이에요.
- 두 봇의 토큰은 반드시 달라야 해요(같으면 버튼 응답을 서로 뺏어서 단타F가 시작을 거부해요).

### 2-3. 제안 피드 (어시스턴트 → 서버)
- 어시스턴트가 회차마다 후보를 고르고 `crypto-watcher/scalp/feed_send.py proposal --coin … --entry … --stop … --tp … --reason "[등급] …" [--auto]`로 **HMAC 서명** 메시지를 ntfy 토픽에 올려요. 서버의 단타F `tick`이 1분마다 읽고, 서명이 맞는 것만 받아요.
- 피드 주소와 비밀키는 어시스턴트 쪽 환경변수 `SCALP_FEED_URL` / `SCALP_FEED_SECRET`에만 있어요 (값은 이 문서에 없음). 서버 쪽은 `set-feed`로 넣어요. 새로 만들려면 서버에서 `set-feed --new`를 쓰고, 그때 나오는 값은 화면 공유나 채팅 없이 새 AI의 비밀값 저장소에만 넣으세요.
- `--auto`가 붙은 제안만 자동주문 회차에서 버튼 없이 주문돼요. `--auto`가 없으면 텔레그램에 [✅ 롱] [❌ 패스] 버튼으로 와요.
- 후보가 없으면 `feed_send.py none --note "…"`를 보내요. :45까지 제안이 없으면 `watchdog`이 알림을 보내고 `auto_fallback=true`라 규칙 스크리너가 대신 후보를 찾아요(스크리너 제안은 항상 버튼이고, 뉴스를 못 읽고, 검증된 전략이 아니에요).
- 후보 스캔: `crypto-watcher/scalp/scan.py`(현물 공개 시세로 거래량 급증 후보, 1h·4h RSI, EMA 추세, ATR). 등급: `grade.py`. 가상 결과 기록: 어시스턴트 박스의 `crypto-watcher/scalp_journal.csv` (`evaluate.py`가 결과, `atr_eval.py`가 ATR 섀도 결과를 채워요).

## 3. 현재 설정 (2026-11-01 19:55 KST)
### 3-1. 단타F `~/scalpbot_futures/config.json` [확인됨: status 출력]
| 항목 | 값 |
|---|---|
| 1회 금액 `per_trade_usdt` | **$180** (11/01 21시 회차부터. 그 전에 열린 ETHFI, ZRO, ZAMA는 $20 그대로 끝나요) |
| 동시 건수 `max_open_trades` / 전체 한도 `total_cap_usdt` | **6건 / $1,080** |
| 하루 새 진입 한도 `daily_budget_usdt` | **$1,440** (= $180 × 8, 4회차 × 회차당 2건과 같아요) |
| 자동주문 | `auto_enabled=true`, `auto_hours=[3,9,16,21]` (모든 회차), `auto_max_per_run=2` (기본값) |
| 자동으로 보내는 등급 | **추천·보통만.** 비추천은 어느 회차에서도 서버로 보내지 않아요 (어시스턴트 쪽 규칙) |
| 방향 / 레버리지 | 롱만, **1배 격리** (코드 상수. 1이 아니면 시작 거부) |
| 익절 | 손절 거리의 **1.3배** (손익비 1.3, 10/21부터). ATR 익절은 기록만 해요 |
| 최대 보유 | **24시간** (`max_hold_hours`) 뒤 시장가 reduceOnly 정리 |
| 늦은 승인 보호 | `min_stop_distance_pct` 1.5%, `wait_for_entry=true` (현재가가 진입가보다 위면 진입가 지정가로 대기, 다음 회차까지 미체결이면 취소) |
| 제외 코인 | BTC, ETH, SOL, XRP, BNB, NEAR (config + 다른 봇 폴더 합집합) [확인됨: check]. ETH·SOL은 스윙F와 같은 지갑·단방향 모드라 **반드시** 빼야 해요. 나머지는 옛 현물 봇 때문에 들어간 거라 지금은 없어도 되지만, 그대로 둬도 문제는 없어요 |
| 기타 | `proposal_source=assistant`, `auto_fallback=true`, 주문 ID 접두사 `scf_`, post-only 진입(메이커 0.02%) |

- 수량 점검: 제안 단계에서 stepSize 때문에 목표 금액의 80% 미만밖에 못 사면 거부해요. 11/01 기준 바이낸스 USDT 무기한 522개 중 1단위가 $36를 넘는 건 BTC뿐이고, 시장가 최대 수량은 가장 작은 코인도 약 $28,900이라 $180에서는 24시간 정리 주문이 막힐 일이 없어요 [확인됨: 공개 exchangeInfo].

### 3-2. 스윙F `~/s7bot_futures/config.json` [설정 명령 실행 확인됨, 최종 jq 출력은 미확인]
| 항목 | 값 |
|---|---|
| `coins` | **["ETH","SOL"]** (XRP 제외) |
| 진입 조건 | 양봉, 몸통 ≥ 고가-저가의 60% (`body_ratio` 0.6), 거래대금 ≥ 직전 20일 평균 × **1.5** (`vol_mult`), 종가 > 직전 20일 최고 종가 |
| 청산 | 종가 < 신호봉 저가, 또는 **10일** 경과 (`hold_days`). 거래소 비상손절은 신호봉 저가 -5% |
| 금액 | `capital_usdt` **700**, `max_order_usdt` **350**, `budget_cap_usdt` **700** (코인당 $350) |
| 레버리지 / 숏 | `leverage` 1, `allow_short` false (코드 상한 2배) |
| 펀딩 필터 | 펀딩비 > 0.05%/8h면 진입 안 함 |
| 상태 | 11/01 저녁 리셋. `state.json`, `journal.csv`, `plans`, `logs`는 `~/s7bot_futures/backups/reset_<날짜시각>/`로 옮겼어요. **11/02 09:15 첫 `run`에서 ETH·SOL 각 $350으로 새 상태 파일이 만들어져요** (코드: `init_state`가 `capital_usdt / len(coins)`로 나눔). 그 전까지 `status`는 "상태 파일이 없어요"가 정상이고, 텔레그램 `/s7f…` 명령도 상태 파일이 생긴 뒤부터 처리돼요 |

### 3-3. 자금
- 11/01 입금 약 $2,337. 선물 지갑 사용 가능 $2,280.81 (19:52 KST, $20 3건 진행 중) [확인됨].
- 봇 한도 합계는 단타 $1,080 + 스윙 $700 = $1,780이에요. **선물 지갑에는 $1,930 이상**(여유분 $150 포함)을 남기고, 나머지 약 $400은 Simple Earn 유동형(USDT)으로 옮기기로 했어요 [이체 완료 여부 미확인].
- 수익 출금 기준: 매월 1일에 선물 잔고가 $1,930을 넘은 만큼만 Simple Earn이나 현물로 옮겨요. 월급에서 모으는 돈도 봇이 아니라 Simple Earn에 먼저 쌓아요.

## 4. 제안 로직과 등급 규칙
- 회차: 03 / 09 / 16 / 21시 KST. 제안은 다음 회차까지 유효하고, 미체결 진입은 다음 회차에 취소돼요.
- 후보: 거래량 급증(현재 배수와 최근 6시간 최고 배수), 24h 상승, 1h·4h 추세(EMA20/50), RSI, 24h 고점 대비 위치, ATR1h. 뉴스, 바이낸스 경고 태그(Monitoring 등), 상장폐지 공지, 극단적인 펀딩비는 어시스턴트가 보고 빼요. 서버도 밈코인, 스테이블, 태그, 상장폐지 공지, 이미 보유 중인 코인을 다시 걸러요.
- 가격: 지지선 근처 눌림 지정가 진입, 손절은 직전 지지 아래(보통 -2.5~-4%), 익절 = 진입 + 1.3 × (진입 - 손절).
- **등급 `crypto-watcher/scalp/grade.py`** (10/30, 가상 44건 분석으로 만든 규칙. 아직 참고용):
  - 점수: 거래량 배수 ≥ 4이면 +1, 4h RSI > 65이면 -1, 1h 추세가 up이 아니면 -1.
  - 1점 이상 **추천**, 0점 **보통**, -1점 이하 **비추천**.
  - 참고 경고(점수 미반영): 얕은 눌림(진입가가 현재가 -0.7% 이내), |펀딩| ≥ 0.1%/8h, ATR1h ≥ 6%.
- 보내는 규칙: 추천·보통만 `--auto`로 보내고, 회차당 최대 2건이에요(서버 `auto_max_per_run=2`와 맞춰요. 3건째는 주문도 버튼도 없이 "건너뜀" 알림만 와요). 비추천은 서버로 보내지 않고 어시스턴트 박스 일지에만 가상 기록해요.
- 이유 텍스트 앞에 `[추천]` / `[보통]`을 붙이고, ATR 익절 참고가(`tp_atr` = 진입 + 1.25 × ATR1h, 최소 +2%)는 박스 일지에만 적어요.

## 5. 실험 계획
- **11/02 ~ 11/15 (2주):** 실제 주문 기준(1.3배 익절)은 그대로 두고 아래 두 가지를 기록으로 비교해요. 결과는 매주 일요일 21시 요약에 넣어요.
  1. **ATR 익절 섀도 비교:** `tp_atr`와 `atr_result`(tp/sl/timeout) vs 실제 1.3배 결과 (11/01 16시 회차부터 기록).
  2. **자동주문 결과의 등급 세분화:** 추천 vs 보통, 그리고 보통 안에서 1h RSI > 70 같은 하위 구분.
- **다음 후보 기준 2개:** `/workspace/backtest_variants`에서 조사 중이에요(손익분기 이동 손절, 시간 손절, 진입 필터 강화, 손익비 변경 등 중에서 2개). [결과 미정] 정해지면 같은 방식으로 기록만 비교하고, 한 변형이 2~4주 연속 확실히 앞설 때만 실제 기준 변경을 같이 정해요.
- **2027-01-03 (토) 10:00 KST, 두 달 판단** (목표 약 200건, 최소 100건):
  - **한 단계 증액**(예: 회당 $180 → $220): 두 달 모두 수수료·펀딩 뺀 순손익이 플러스이고 승률 ≥ 45%.
  - **유지:** 순손익이 0 근처이거나 한 달은 플러스, 한 달은 마이너스.
  - **축소 또는 중단:** 두 달 합계가 마이너스이거나 승률 < 43%.
  - 증액은 한 달에 한 단계씩만 해요.
- **손실 규칙(상시):** 선물 지갑 잔고 < **$1,700**이면 회당 $150으로 줄이고, < **$1,600**이면 멈추고 다시 검토해요.
- 거래 횟수를 늘리려고 기준을 낮추지 않기로 했어요(약한 후보가 늘어 거래당 수익이 더 얇아져요).

## 6. 성과 기록
### 6-1. 단타 실거래 (서버, 회당 $20, 10/26 ~ 11/01) [확인됨: `server_records/scalp_live_summary_20261101.md`]
- 종료 31건, **15승 16패 (승률 48%)**, 미체결·취소 6건.
- 거래소 기준 순손익 **+$0.76** (실현 +$1.14, 수수료 -$0.36, 펀딩 -$0.02). 거래당 약 **+0.12%**.
- 자동주문: 진입 7건, 종료 5건 중 1승, 실제 -$1.95. 직접 승인: 실제 +$2.72. 표본이 작아서 판단은 일러요.
- 가상과 실제가 달랐던 건: SHELL(늦게 체결돼서 실제는 손절), BEAMX 10/30 16시(가상 익절, 실제는 익절가 위라 미체결).
- 19:52 KST 기준 진행 중: ETHFI, ZRO, ZAMA (각 $20). 11/01 03시 RUNE 손절(-3.5%), 09시 LIT 익절(+3.49%).
- 서버 원본 `journal.csv`는 서버에만 있어요. 박스에는 요약만 저장됐어요 (붙여 준 출력이 중간에 잘려서 원본 전체는 박스에 없어요).

### 6-2. 단타 가상 기록 (어시스턴트 박스 `crypto-watcher/scalp_journal.csv`, 10/18 ~ 11/01 16시, 67건) [확인됨]
- 결과: 익절 25, 손절 26, 시간 정리 5, 미체결 6, 진행 중 3, 대기 2.
- 확정 56건 평균 **+0.27%/건** (수수료 차감 후 가상). 등급별: 추천 11건 8승 평균 +2.01%, 보통 32건 16승 +0.46%, 비추천 13건 4승 -1.68%.
- 대화에서 말한 "2주 가상 +0.33%"는 11/01 리뷰 시점 숫자예요. 지금 파일로 다시 계산하면 +0.27%예요.
- 10/30 분석(`crypto-watcher/scalp/analysis/REPORT.md`): 전반부(10/18~25)에는 등급 차이가 없었고 후반부에만 갈렸어요. 그래서 등급은 아직 참고용이에요.

### 6-3. 스윙 백테스트 (선물 일봉 + 실제 펀딩, 비용 왕복 0.1% + 슬리피지, 1배 복리) [확인됨: `backtest_longshort/`]
| 조건 | 기간 | 3코인(ETH·SOL·XRP) | 2코인(ETH·SOL) |
|---|---|---|---|
| 거래대금 2배, 10일, 롱만 | 2021~ | 연 +7.6%, MDD 29.7% | 연 +11.2%, MDD 24.6% |
| 거래대금 2배, 10일, 롱만 | 2024~ | 연 -0.1%, MDD 27.4% | 연 +5.0%, MDD 15.7% |
| **거래대금 1.5배, 10일, 롱만 (현재 설정)** | 2024~ | 연 +12.9%, MDD 24%, 승 56% | **연 +7.2%, MDD 31%, 승 62% (29건)** |
| 거래대금 1.5배, 10일, 롱만 | 2021~ | 연 +37.1%, MDD 30% | 연 +45.0%, MDD 30% |
- 숏은 200일선 필터를 붙여도 단독으로는 모든 기간 마이너스라 꺼 뒀어요.
- 1.5배는 같은 데이터로 여러 조건을 돌려 고른 값이라 **과최적화 가능성이 커요.** 그래서 작은 금액 실전 테스트로 보고 있어요. 2021년 성과는 SOL 급등 하나의 영향이 커서 2024년 이후 숫자를 더 믿어요.
- 옛 현물 검증(10/18, `HANDOVER_old_20261018_spot.md` 8장): 스윙 변형 약 40개가 탈락했고, S7은 검증 기준 10개 중 5개에서 탈락했어요. 예전 단타 자동 규칙 백테스트도 손실이었어요. 그래서 단타는 실거래 기록으로만 판단해요.

## 7. 운영 명령어 (서버에서 운영자가 실행)
```bash
# 현황 / 점검
cd ~/scalpbot_futures && python3 scalpbot_futures.py status          # 예산, 진행 중, 자동주문 상태
cd ~/scalpbot_futures && python3 scalpbot_futures.py check           # 서버 연결, 키 권한(출금=False, IP제한=True), 계정 모드, 열린 주문
cd ~/scalpbot_futures && python3 scalpbot_futures.py income 14       # 거래소 기준 실현/수수료/펀딩/순손익 (일별·주별)
cd ~/s7bot_futures && python3 s7bot_futures.py status
cd ~/s7bot_futures && python3 s7bot_futures.py check
cd ~/s7bot_futures && python3 s7bot_futures.py income 30
cat ~/scalpbot_futures/journal.csv                                   # 단타 일지 (어시스턴트에게 줄 때)
cd ~/scalpbot_futures && python3 scalpbot_futures.py guards          # (1.7) 안전장치: 오늘 실현 손익/한도, BTC 24h·1h, 피드 미수신 연속 회차
cd ~/scalpbot_futures && python3 scalpbot_futures.py real-sync       # (1.7) 실전 체결 대조 지금 실행 → real_trades.csv (봇보드 'CSV 받기')
jq '{coins, vol_mult, hold_days, capital_usdt, max_order_usdt, budget_cap_usdt}' ~/s7bot_futures/config.json

# 자동주문 끄기/켜기 (config의 auto_enabled만 바뀜)
#   텔레그램: /autooff  /autoon        CLI: cd ~/scalpbot_futures && python3 scalpbot_futures.py auto off
# 킬 스위치 (단타: 새 진입·미체결 진입만 막고 손절/익절은 유지)
#   텔레그램: /sfstop  /sfresume       CLI: python3 scalpbot_futures.py stop / resume
# 스윙 킬 스위치 (새 진입만 막고, 전략 청산은 계속 실행): /s7fstop  /s7fresume

# 설정 백업
D=$(date +%Y%m%d_%H%M); cp ~/scalpbot_futures/config.json ~/scalpbot_futures/config.json.bak_$D; cp ~/s7bot_futures/config.json ~/s7bot_futures/config.json.bak_$D

# 단타 금액 변경 (바로 적용됨. 예: 손실 규칙으로 $150)
cd ~/scalpbot_futures && jq '.per_trade_usdt=150 | .total_cap_usdt=900 | .daily_budget_usdt=1200' config.json > config.json.new && mv config.json.new config.json

# 스윙 금액 변경: capital_usdt는 상태 파일을 처음 만들 때만 쓰여요.
#   포지션이 없을 때 리셋(아래) 후 config를 바꾸거나, state.json의 sleeves.<코인>.cash를 직접 고쳐야 해요 (AI와 한 줄씩 확인).

# 리셋 (지우지 않고 백업 폴더로 이동). 포지션과 미체결 주문이 0일 때만, 회차 시간(:00~:15)을 피해서
D=$(date +%Y%m%d_%H%M); cd ~/s7bot_futures && mkdir -p backups/reset_$D && for f in state.json journal.csv plans logs; do [ -e "$f" ] && mv "$f" backups/reset_$D/; done; mkdir -p logs
#   income_ledger.csv는 옮기지 않아요 (봇보드의 30일 손익 기록 유지)

# 코드 업데이트 / 롤백 / 버전 확인
~/tradingbot-futures/update.sh --dry-run ; ~/tradingbot-futures/update.sh ; ~/tradingbot-futures/update.sh status
~/tradingbot-futures/update.sh rollback scalp      # s7 / scalp / botboard

# 기타
crontab -l ; systemctl --user status botboard ; systemctl --user restart botboard ; journalctl --user -u botboard -n 50
tail -n 50 ~/scalpbot_futures/logs/scalpbot_futures.log ; tail -n 50 ~/scalpbot_futures/logs/tick.log ; tail -n 50 ~/s7bot_futures/logs/cron.log
python3 -m json.tool config.json > /dev/null && echo OK            # config 편집 후 문법 확인
```
- 고장 대응: 일지와 거래소가 다르면 `repair-journal`(기본 미리보기, `--apply`는 백업 후 적용). 단타 `unprotected`면 앱에서 직접 손절/익절을 걸거나 정리하세요. 바이낸스 장애 중에는 같은 주문을 손으로 다시 넣지 마세요(중복 진입 위험).
- 코드 수정 흐름: 어시스턴트 박스 `/workspace/tradingbot-futures`가 원본이에요. 고치고 selftest를 통과시킨 뒤 `tools/secret_scan.sh`로 비밀값을 검사하고 GitHub에 올려요(`PATCH_WORKFLOW.md`). 서버에서는 운영자가 `update.sh`를 실행해요. 박스의 GitHub 토큰은 환경변수 `GITHUB_TRADING_BOTS_TOKEN`(이 저장소 전용)이에요. 값은 출력하거나 파일에 쓰지 마세요.

## 8. 보안 규칙
1. 바이낸스 API 키는 **거래 전용**: 선물=True, **출금=False**, **IP 제한=True**(<SERVER_IP>만), 현물거래=False [확인됨: 두 봇 check].
2. **프로그램마다 다른 키**를 써요. check가 다른 봇 폴더 키와 겹치는지 검사해요 [확인됨: 모두 "다른 키 ✅"].
3. 비밀값은 서버에서 `set-keys`(바이낸스), `set-token`(텔레그램), `set-feed`(피드)로만 넣어요. 입력은 화면에 안 보이고 `.env`(600 권한)에 저장돼요. **채팅, 스크린샷, 문서에 절대 붙여 넣지 않아요.** 노출되면 즉시 폐기하고 다시 만들어요.
4. 현물에서는 레버리지·마진을 쓰지 않아요. 선물 단타는 항상 1배(코드에 고정), 스윙은 기본 1배이고 검토를 거친 뒤에만 최대 2배까지(코드 상한 2배). 숏은 꺼 둬요.
5. 어시스턴트(AI)는 **바이낸스에 직접 주문하지 않고**, 서버 설정도 직접 바꾸지 않아요. 서버 접근 권한이 없고, 명령은 운영자가 직접 실행해요. 어시스턴트가 하는 일은 제안 피드 전송, 기록 분석, 코드 수정과 저장소 반영까지예요.
6. 바이낸스 계정은 2단계 인증과 출금 주소 화이트리스트를 켜 두세요. SSH 키는 운영자 PC에만 두세요.
7. 피드는 HMAC 서명만 믿어요. 서명이 틀린 메시지는 무시하고 횟수를 세요.

## 9. 루틴 (어시스턴트 쪽 예약 작업) [어시스턴트 기억 기준. 새 AI는 같은 일정으로 다시 만들어야 해요]
| 일정 (KST) | 내용 |
|---|---|
| 매일 03:00 / 09:00 / 16:00 / 21:00 직후 (약 :13~:15) | 단타 후보 스캔 → 등급 → 추천·보통 최대 2건을 `feed_send.py --auto`로 전송 (없으면 `none`). 박스 일지 기록, `evaluate.py`와 `atr_eval.py`로 지난 결과 갱신, 채팅으로 요약 |
| 매주 일요일 21:00 회차 | 주간 요약: 승률, 실제 평균 손익비, 등급별 결과, ATR 익절 섀도 비교, 자동 vs 직접 승인 |
| 매주(또는 팟캐스트 때) | `botboard/weekly_econ.json` 갱신·푸시 (봇보드 경제 흐름 카드의 주간 요약 글; 10일 넘게 안 바뀌면 경고). 지표 숫자는 서버가 자동 |
| 매일 12:00 | 점심 경제 뉴스 팟캐스트(약 5분 음성): 한국 경제, 미국 증시와 금리, 환율, 원자재, 경제 용어 하나(이미 다룬 용어 반복 금지) |
| 2027-01-03 (토) 10:00 | 두 달 판단 (5장 기준). 필요하면 서버 `journal.csv`와 `income 60` 출력을 요청 |

## 10. 미해결 / 다음 할 일
- [ ] **봇보드 3.1.0 + 주식봇 0.1.2 배포**: `cd ~/tradingbot-futures && git pull --ff-only && ./update.sh botboard stock` → healthz `ok 3.1.0-futures`. 자산 배분은 `~/stockbot_toss/balance_snapshot.json`(15분·시작 직후, 부동산=O, 주식=그 외+현금). 확인: `cd ~/stockbot_toss && .venv/bin/python stockbot_toss.py balance-snapshot --check` (비밀 없음). 11월 이체가 월 손익에 안 들어가면 `cd ~/scalpbot_futures && python3 scalpbot_futures.py income 7 --backfill 90` (읽기 전용). `allocation.json`·`capital_ledger.json` 은 그대로.
- [ ] **봇보드 3.0.0 배포**: `cd ~/tradingbot-futures && git pull --ff-only && ./update.sh botboard` → `curl -s localhost:8080/healthz` 가 `ok 3.0.0-futures`. 스윙 탭은 없고 합계에 스윙(종료) 한 줄, 경제 일정은 자동, 단타 카드에 BTC 급락 휴식, 주식봇은 파일 없으면 "아직 연결 안 됨", 자산 배분은 화면 또는 `python3 botboard.py allocation`. `capital_ledger.json`·`allocation.json`·`botboard.json` 은 그대로.
- [ ] **봇보드 2.9.0 + 단타F 1.7.0 배포 (12/3 작성)**: `cd ~/tradingbot-futures && git pull && ./update.sh scalp botboard` → healthz `ok 2.9.0-futures`,
  `cd ~/scalpbot_futures && python3 scalpbot_futures.py guards` 로 안전장치 3줄 확인, 텔레그램 `/sfstatus` 에 🛡 줄 확인, 30분 안에 `real_trades.csv` 생김(바로: `real-sync`).
  아래 "서버 안전장치·실전 체결 대조 (1.7.0)" 참고.
- [ ] **11/02 09:15 이후** 스윙F `status`에 ETH·SOL 각 $350 대기가 보이는지 확인해요. 설정 확인용 `jq` 출력도 아직 못 받았어요.
- [ ] **오늘 21시 회차** 이후 단타F 첫 자동주문이 🤖 표시와 $180으로 들어갔는지 `status`로 확인해요(16시 ZAMA는 `auto_hours` 설정 전이라 `auto=fallback`, 즉 버튼으로 받은 건이에요).
- [ ] 남는 약 $400을 Simple Earn으로 옮기고, 선물 지갑에 $1,930 이상 남았는지 확인해요.
- [ ] 서버 코드 버전 확인: `~/tradingbot-futures/update.sh status` (기대값: 단타F 1.3.1-futures-exitfix, 스윙F 1.2-futures-fillfix, 봇보드 2.2.2-futures).
- [ ] 봇보드 2.5.0 + 단타F 1.5.0 (`order` 주문 관리·`order_sync` 불일치 표시) 배포: `~/tradingbot-futures/update.sh` → healthz `ok 2.5.0-futures`, 단타F 행에 '관리' 버튼 확인. 자세한 건 `botboard/README.md` 의 2.5.0 변경.
- [ ] 봇보드 2.6.0 (단타 월간 손익 달력) 배포: `~/tradingbot-futures/update.sh botboard` → healthz `ok 2.6.0-futures`, 단타 선물·요약 탭에 달력·호버 승률 확인. 자세한 건 `botboard/README.md` 의 2.6.0 변경.
- [ ] 봇보드 2.8.0 (경제 지표 자동 갱신 + 자금·출금 기록) 배포: `cd ~/tradingbot-futures && git pull && ./update.sh botboard` → healthz `ok 2.8.0-futures`, 계좌 카드 아래 '자금 · 출금' 카드와 경제 흐름 카드의 '실시간 지표' 확인. 시작 자본 $2,338(`start_capital`), 기록은 서버 `~/botboard/capital_ledger.json`(저장소 밖, update.sh 보호). 경제 지표는 서버가 Yahoo/Binance 공개 시세에서 10분마다 받아 오고(`econ_live`), 주간 글 `weekly_econ.json` 은 여전히 피코가 올려야 바뀌어요(11/15 이후 멈췄던 원인). 출금 규칙: 이익 난 달만·이월 손실 먼저 메우고 50%, (잔고+총 출금)이 시작×2($4,676)이면 잔고 20%, 단타 1회×동시×1.01 은 항상 남김. 자세한 건 `botboard/README.md` 의 2.8.0 변경.
- [ ] 봇보드 2.7.0 + 단타F 1.6.0 (총 한도 자동 = 1회×동시, 보유금 확인·주문 직전 보유금 가드) 배포: `~/tradingbot-futures/update.sh` (2.6.0 도 같이 올라가요) → healthz `ok 2.7.0-futures`, 단타 설정 카드에 총 한도(자동)·필요 증거금·보유금 줄 확인. 자세한 건 `botboard/README.md` 의 2.7.0 변경.
- [ ] (이전) 봇보드 2.3.0 + 스윙F 1.3 / 단타F 1.4.0 (`close` 명령) 배포: `~/tradingbot-futures/update.sh` 실행 후 봇보드에서 설정 카드·종료 버튼이 보이는지 확인해요. 자세한 건 `botboard/README.md` 의 2.3.0 변경.
- [ ] 11/15: ATR 익절 + 등급 세분화 2주 결과 정리. 그 다음 후보 기준 2개(`backtest_variants`) 섀도 비교 시작.
- [ ] 옛 현물 폴더(`~/c4bot`, `~/s7bot`, `~/scalpbot`) 백업 후 삭제와 현물 API 키 3개 삭제. 삭제 전에 단타F 피드 설정이 `~/scalpbot`에 의존하지 않는지 확인해요(`set-feed --copy-spot`으로 값이 이미 복사됐는지).
- [ ] 저장소 문서 갱신(다음 패치 때 함께): `scalpbot_futures/README.md`와 루트 `README.md`의 "$20/회", "ETH·SOL·XRP", "auto_hours 03시만" 문구, `feed_send.py` 도움말의 "(03:00 run only)" 문구가 옛날 것이에요. 동작에는 영향이 없어요.
- [ ] 서버 원본 일지를 주기적으로 받아 박스에 보관해요(지금은 11/01 요약만 있어요).
- [ ] 2027-01-03 두 달 판단 → 증액·유지·축소 결정.
- [ ] 구독이 끝나면: `proposal_source`를 `screener`로 바꾸거나 `auto_fallback`에 맡기는데, 스크리너는 뉴스를 못 보고 검증되지 않았으니 금액을 줄이세요. 다른 AI가 제안을 보내려면 `feed_send.py`의 HMAC 형식을 따르고, 피드 비밀값은 서버에서 `set-feed --new`로 새로 만들어요.


### ATR 익절 배수 그림자 (1.00 / 1.25 / 1.50)
- 실주문 익절은 그대로 진입 + 1.25×ATR1h (최소 +2%) 입니다. 1.00×와 1.50×는 저널 그림자만 기록해요 (`crypto-watcher/scalp/atr_eval.py`, `atr_mult_report.py`).
- 서버 자동규칙 백테스트 로그: `~/backtest_plan/results/scalp_atr_mult/` (`bt_scalp_atr_mult.py` 를 `~/backtest_plan/` 에 두고 실행). `update.sh` 로 봇을 재배포할 필요는 없어요.


### 서버 안전장치·피드 미수신 알림·실전 체결 대조 (단타F 1.7.0 / 봇보드 2.9.0, 2026-12-03)
- 배경: 12/3 저녁 BTC 24시간 -9% 급락과 피코 쪽 피드 값 유실. 피코 루틴에만 있던 급락 휴식을 서버에도 넣어서 피코가 멈춰도 지켜지게 했어요.
- **하루 손실 한도:** 오늘(KST) 종료된 단타 실현 순손익 ≤ -$40 (`daily_loss_limit_usdt`) → 그날 남은 시간 새 진입(자동·버튼) 금지, 알림 1번, 다음 날 0시 해제.
  ($250 × 손절 약 -3.5% ≈ -$9 이라 손절 4~5번에 해당.) 피코 루틴의 "하루 B -8% 쉬기"는 12/17까지 기록만 하는 실험이라 별개예요.
- **BTC 급락 가드:** BTCUSDT 24h ≤ -8% 또는 최근 6시간 안 1시간봉 ≤ -5% 이면 래치를 잡고 새 진입을 막아요. (1.7.1) 숫자가 풀려도 되돌림이 확인될 때까지 유지해요.
  재개 조건(모두 필요, 그 순간 발동 조건도 꺼져 있어야 함): 저점 대비 +3%(`btc_guard_rebound_pct`) · 최근 2시간 신저점 없음(`btc_guard_nolow_h`) · 직전 마감 1시간 양봉 2개(`btc_guard_green_n`). 저점(`crash_low`)은 발동 이후 최저가, 상태 파일에 저장.
  48시간(`btc_guard_max_h`)이 지나도 되돌림이 없으면 알림 1번, 자동 해제는 안 함. 시세 30분 이상 실패 시 래치 유지·신규 발동/해제 안 함.
  기준은 데이터로 찾은 최적값이 아니라 판단으로 정한 선이라 1/3 리뷰 때 12월 데이터로 다시 봐요.

### BTC 급락 가드 되돌림 재개 (단타F 1.7.1-futures-rebound, 2026-12-04)
- 배포: `cd ~/tradingbot-futures && git pull && ./update.sh scalp` → `python3 scalpbot_futures.py guards` 에 저점·대비 %·양봉·남은 조건, `/sfstatus` 🛡 줄 확인. 봇보드 버전은 그대로 2.9.0-futures.
- 이미 가드가 켜진 채로 올리면, 기존 `btc_on` 래치를 유지하고 저점이 없으면 그때의 최근 6시간 최저가로 채워요. 24h/1h 숫자만 좋아져도 바로 풀리지 않아요.
- 두 가드 모두 이미 잡은 포지션의 손절/익절과 걸려 있는 미체결 진입은 건드리지 않아요. 미체결까지 막으려면 `/sfstop`.
- **피드 미수신:** :45 에 그 회차 피드가 없으면 `⚠️ 피드 미수신 N회차째` 알림. `fallback_buttons=false` 로 대체 버튼을 끌 수 있어요 (기본 true = 예전 동작).
- **실전 체결 대조:** 서버 `~/scalpbot_futures/real_trades.csv` (바이낸스 userTrades·수수료·펀딩 기준, 30분마다). 봇보드 단타F 카드 "실전 체결" 칸과
  `GET /api/real_trades(.csv)`. 박스에서 `python3 tools/reconcile_journal.py --real <CSV> --since 2026-12-04` 로 저널(가상 B)과 진입가 차이·결과 불일치·미체결을 비교해요.
- **봇보드 홈 화면 앱:** http(`http://<SERVER_HOST>:8080`)에서는 Chrome "홈 화면에 추가 → 바로가기"(탭으로 열림). 주소창 없는 앱 설치는 HTTPS 가 필요해서
  서버에서 `sudo tailscale serve --bg 8080` → `https://<SERVER_HOST>.<tailnet>.ts.net` 을 `allowed_hosts` 에 넣고 재시작 → 폰 Chrome ⋮ → 앱 설치. 자세한 건 `botboard/README.md` 방법 C.
