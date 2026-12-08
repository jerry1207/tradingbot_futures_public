# 주식봇 (토스증권, 한국·미국)

토스증권 Open API 로 한국 주식과 미국 주식을 **롱만, 레버리지 없이** 다루는 봇입니다. 코드만 저장소에 있어요. 키, 토큰, `config.json`, 상태, 일지는 서버에만 두고 커밋하지 마세요.

토스에는 **모의투자 서버가 없습니다.** 그래서 기본값은 `dry_run: true` 이고, 이 값인 동안은 주문을 보내지 않고 일지에만 적어요. `false` 로 바꾸는 것은 운영자가 직접 하세요.

스펙은 `https://openapi.tossinvest.com` (이 코드를 맞출 때 REST 1.2.32) 입니다. 토큰은 클라이언트당 하나뿐이라 새로 받으면 이전 토큰이 바로 무효가 됩니다. 갱신 토큰은 없어요.

## 기본 규칙

| 항목 | 값 |
|---|---|
| 방향 | 롱만. `leverage` 는 1, `allow_short` 는 false. 아니면 시작을 거부해요 |
| 한국 1회 금액 | 500,000원 (`markets.KR.order_krw`). 검증 뒤에 약 100만 원으로 올리려면 이 값만 바꾸면 돼요 |
| 미국 1회 금액 | 300,000원. 같은 방식으로 나중에 약 100만 원 |
| 금액 상한 | `max_order_krw` 100만 원. 1억 원 이상은 코드에서 항상 거부 (`confirmHighValueOrder` 를 자동으로 켜지 않아요) |
| 동시 보유 | 시장마다 2건 |
| 하루 신규 | 시장마다 2건 |
| 하루 손실 | 실현 손실이 `daily_loss_limit_krw`(15만 원) 이하면 그날 신규 진입 중지 |
| 킬 스위치 | `stop` 또는 텔레그램 `/ststop`. 새 진입만 막고, 이미 건 손절·익절은 유지 |
| 손절·익절 | 체결된 뒤에 서버 OCO (둘 다 매도 지정가). 한국은 매수 미체결이 남아 있으면 매도를 넣지 않아요 (409) |
| 보유 | 한국 기본 5거래일. 넘으면 OCO 를 취소하고 시장가 매도 |
| 주문 번호 | 모든 주문에 `clientOrderId` (10분간 같은 값이면 같은 주문) |
| 미국 달러 | 주문 전에 USD 매수가능을 봅니다. 원화는 자동으로 바뀌지 않아요 |
| 미국 진입 | 백테스트에서 규칙 통과 칸이 없어 **`trade: false`**. 켜기 전에는 일지도 안 남겨요 |
| 장 시간 | 한국 09:00–15:30 KST. 미국 겨울 23:30–06:00, 여름 22:30–05:00. 캘린더 API 가 있으면 휴장을 우선 |
| 진입 창 | 한국 14:30–15:00 (`kr_afternoon`) |
| 남용 | 잘게 쪼개지 않아요. 주문 사이 최소 30초 |
| 시그널 | `strategy.py` 가 만들고 `execution.py` 가 한도를 적용해요. `signal_source` 를 `feed` 로 두면 `feed_send.py` 후보를 받아요 |

2주 검증이 끝난 뒤 금액을 올릴 때는 `order_krw` 만 바꾸세요. 한 시장에 값이 하나입니다.

## 첫 전략 (백테스트)

`backtest/SUMMARY.md`, 전체 표는 `backtest/results.txt`.

한국 기본은 **거래량 2배 + 20일 신고가 돌파**, 다음날 종가 부근(14:30–15:00), 5거래일, 손절 −5%, 익절 +5% 입니다. 1주가 50만 원을 넘으면 건너뜁니다.

이 칸은 2022–2023 평균 +0.35% (260건), 2024년 이후 +0.27% (484건, 승률 51.7%)입니다. 두 기간이 모두 플러스인 칸이 몇 개 더 있고, 미리 적어 둔 규칙이 그중에서 이 칸을 골랐습니다. 전체 슬리브 최대낙폭은 29%입니다. **2026년만 보면 평균 −0.21% (182건)** 이라, 최근은 규칙이 기대했던 것과 다릅니다. 거래당 차이는 비용(왕복 0.23%)을 뺀 뒤의 숫자라 얇습니다. 같은 기간 코스피는 많이 올랐고, 이 전략이 지수를 이겼다는 말은 하지 않아요.

미국은 96칸 모두 두 기간 플러스를 넘기지 못했습니다. 그래서 미국은 꺼 둡니다.

시그널과 주문은 분리되어 있습니다. 나중에 단타봇 `feed_send.py` 처럼 바깥에서 후보를 넣을 수 있어요.

```bash
python3 feed_send.py proposal --market KR --symbol 005930 --reason "후보" --inbox ~/stockbot_toss/inbox
```

`config.json` 의 `signal_source` 를 `feed` 또는 `both` 로 바꾸면 그 후보를 한도 검사 뒤에 받습니다. 피드는 HMAC 서명이 맞을 때만 인정해요 (`ST_FEED_SECRET`).

## 오늘 밤 (12/7 KST) 설치

서버는 클라우드 서버, 고정 IP **<SERVER_IP>**, 시간대 Asia/Seoul 입니다. 배포는 운영자가 `git pull` / `update.sh` 로 하세요.

1. 토스증권 **PC 웹(WTS)** → 설정 → Open API 에서 `client_id`, `client_secret` 을 발급합니다. 앱에는 이 화면이 없어요.
2. 같은 화면 아래 **허용 IP** 에 `<SERVER_IP>` 만 등록합니다. 토큰 발급과 웹소켓도 이 IP 가 아니면 403 입니다.
3. 국내 주문을 쓸 계좌의 투자자지시 거래소를 **통합(SOR)** 으로 둡니다. KRX 나 NXT 만 가리키면 주문은 `422 investor-exchange-not-integrated` 로 거절됩니다. API 로 바꿀 수 없어요.
4. 서버에서:

```bash
cd ~/tradingbot-futures && git pull
~/tradingbot-futures/stockbot_toss/setup.sh
```

`setup.sh` 가 코드를 `~/stockbot_toss` 로 복사하고, config(`dry_run=true`), 자체 테스트, systemd 사용자 서비스 `stockbot-toss` 를 만듭니다. `config.json` 과 `.env` 는 이후 `update.sh` 가 덮어쓰지 않아요.

5. 키는 서버에서만 넣습니다. 채팅이나 스크린샷에 붙이지 마세요.

```bash
cd ~/stockbot_toss
.venv/bin/python stockbot_toss.py set-keys
systemctl --user stop stockbot-toss
.venv/bin/python check_readonly.py
systemctl --user start stockbot-toss
```

`check_readonly.py` 는 토큰, 계좌, 보유, 원화·달러 매수가능, 수수료, 삼성전자·SK하이닉스·AAPL·MSFT 시세만 출력합니다. **주문은 내지 않습니다.** 계좌번호는 끝 4자리만 보여주고, 키와 토큰은 찍지 않아요.

점검은 봇을 잠깐 멈추고 하세요. 토큰은 클라이언트당 하나라, 동시에 새로 받으면 서로 끊깁니다. 파일 캐시(`token_cache.json`)를 같이 쓰도록 해 두었지만, 점검과 매매를 겹치지 않는 편이 안전합니다.

6. 텔레그램을 쓰려면 BotFather 로 **이 봇 전용** 봇을 만들고 `set-token` → `tgtest`. 명령은 `/ststatus` `/ststop` `/stresume` 입니다. 단타·스윙 봇과 토큰을 공유하지 마세요.

7. `dry_run` 은 `true` 로 두세요. 한국 장 14:30–15:00 에 조건이 맞으면 `journal_dry.csv` 에 `would_buy` 만 쌓입니다. 실주문은 일지를 본 뒤에 `config.json` 의 `dry_run` 만 `false` 로 바꿉니다. 서비스를 재시작하면 적용돼요.

미국을 나중에 켜려면 `markets.US.trade` 를 `true` 로 하고, **달러 현금**이 주문 금액보다 많은지 `check_readonly.py` 의 USD 매수가능으로 확인하세요. 부족하면 422 이고, 봇도 그 경우 주문을 내지 않습니다.

## 명령

| 명령 | 하는 일 |
|---|---|
| `check_readonly.py` | 읽기 전용 첫 점검. 주문 없음 |
| `stockbot_toss.py check` | 설정 요약 + 같은 읽기 점검. 키가 없으면 연결만 생략하고 성공으로 끝나요 (`update.sh` 용) |
| `scan` | 시그널만 출력. 주문 없음 |
| `tick` / `serve` | 한 번 / 상시. systemd 는 `serve` |
| `status` | 금액, 창, 열린 기록 |
| `stop` / `resume` | 킬 스위치 |
| `journal` | 일지 출력 |
| `set-keys` / `set-token` / `tgtest` | 비밀값. 화면 입력, `.env` 권한 600 |
| `selftest` | 네트워크 없이 규칙 검사 |
| `balance-snapshot` | 토스 잔고를 `balance_snapshot.json` 에 다시 씀 (읽기 전용 GET). `--check` 는 파일만 보고 토스에 접속하지 않음 |

## 잔고 스냅샷 (봇보드 자산 배분)

토스 토큰은 클라이언트당 하나라 봇보드가 따로 로그인하지 않아요. 이 봇이 `serve` 로 떠 있는 동안, 시작 직후와 그 다음부터 15분(`balance_snapshot_sec`, 기본 900초)마다 읽기 조회로 `~/stockbot_toss/balance_snapshot.json` 을 덮어씁니다. 권한은 600. 키·토큰·계좌번호는 넣지 않아요.

- 부동산 = 심볼 `O`(미국, 리얼티인컴) 평가금액을 조회한 환율로 바꾼 원화
- 주식 = 그 외 종목 + 원화 현금(`cashBuyingPower`) + 달러 현금을 같은 환율로 바꾼 원화

`dry_run` 은 그대로입니다. 주문 API 는 부르지 않아요. 확인(비밀 값은 안 나옵니다):

```bash
cd ~/stockbot_toss && .venv/bin/python stockbot_toss.py balance-snapshot --check
```

서비스:

```bash
systemctl --user status stockbot-toss
systemctl --user restart stockbot-toss
journalctl --user -u stockbot-toss -n 50
```

이미 `~/stockbot_toss` 가 있으면 이후 코드는 `~/tradingbot-futures/update.sh stock` 으로 받습니다. 처음 설치(폴더·서비스)는 `setup.sh` 입니다. `update.sh` 는 `config.json`, `.env`, `state*.json`, `token_cache.json`, `balance_snapshot.json`, 일지, `logs/` 를 건드리지 않아요.

## 파일

| 파일 | 역할 |
|---|---|
| `toss_client.py` | 토큰 캐시, 속도 제한, 429 의 `Retry-After`, 읽기 전용 클라이언트 |
| `balance_snapshot.py` | 읽기 전용 잔고 스냅샷. 봇보드 자산 배분이 이 파일만 읽어요 |
| `strategy.py` | 시그널만 |
| `execution.py` | 한도, 주문 본문, OCO |
| `market_hours.py` | 한국·미국 정규장, 서머타임 |
| `wsutil.py` | 웹소켓. 재연결 뒤 `GET /orders` 와 조건주문으로 다시 맞춤 |
| `feed.py` / `feed_send.py` | 서명된 외부 후보 |
| `backtest/` | 일봉 격자. 캐시(`backtest/cache/`)는 커밋하지 않아요 |

백테스트 라이브러리(yfinance 등)는 서버 봇에 필요 없습니다. 봇은 표준 라이브러리만 씁니다.

## 알아 둘 제한

- 미국 1주가 예산(약 210달러)보다 비싸고, 창이 정규장 마감 1시간 안이면 금액 주문이 거절됩니다. 개장 직후 창에서만 금액 시장가를 쓸 수 있어요. 지금은 미국 진입 자체가 꺼져 있습니다.
- OCO 는 지정가만 됩니다. 갭으로 손절 지정가가 안 맞으면 시간 정리가 시장가로 뒷처리합니다.
- 웹소켓이 끊긴 동안의 주문 이벤트는 다시 오지 않습니다. 붙을 때마다 주문 목록을 다시 읽어요.
- 아주 작은 주문을 짧은 시간에 많이 내면 이상 거래로 막힐 수 있어, 쪼개기 없이 하루 2건으로 제한합니다.
- API 로 받은 시세는 본인 매매에만 쓰세요. 다른 사람에게 배포하면 약관 밖입니다.
