# tradingbot_futures_public

이 저장소는 비공개 원본을 정리한 **공개용 복사본**입니다. 서버 주소, 키 파일 경로, 개인 식별 정보는 자리 표시자(`<SERVER_IP>`, `<SERVER_HOST>`, `<KEY_FILE>` 등)로 바꿔 두었습니다. 실제 API 키·토큰·설정·거래 기록은 들어 있지 않습니다.

> 프로젝트 전체 인수인계 문서(목표·현재 설정·실험 계획·판단 기준·명령어·보안 규칙): [HANDOVER.md](HANDOVER.md)

바이낸스 USDT-M 선물 봇 코드 저장소. **코드만** 있어요. 키·토큰·설정·상태·거래 기록은 서버에만 있고 여기엔 절대 올리지 않아요.

| 폴더 | 서버 위치 | 내용 |
|---|---|---|
| `s7bot_futures/` | `~/s7bot_futures` | 스윙F (ETH·SOL, 거래량 1.5배, 10일 보유, 1배 롱, 매일 09:15) |
| `scalpbot_futures/` | `~/scalpbot_futures` | 단타F (전 회차 자동주문 03/09/16/21시, 1배 롱, $180/회) |
| `botboard/` | `~/botboard` | 봇보드 3.1 (단타·출금·경제 일정·토스 잔고 자동 배분. 스윙은 종료 손익만) |
| `stockbot_toss/` | `~/stockbot_toss` | 토스증권 한국·미국 주식 (기본 dry_run, 롱만) |
| `update.sh` | `~/tradingbot-futures/update.sh` | 서버 업데이트 스크립트 |

## 패치 받기 (서버에서)

```bash
~/tradingbot-futures/update.sh --dry-run   # 미리보기 (아무것도 안 바꿈)
~/tradingbot-futures/update.sh             # 적용 (전체)
~/tradingbot-futures/update.sh scalp       # 단타F만 (s7 / scalp / botboard / stock)
```

update.sh 가 하는 일:
1. `git pull --ff-only` 로 새 코드를 받고, 지난 업데이트 이후 커밋 목록을 보여줘요.
2. 실제로 내용이 바뀐 봇만 골라서, 저장소 사본으로 `selftest` 를 돌려요. 실패하면 **그 봇은 교체하지 않아요**.
3. 바뀔 코드 파일만 `~/backups/<봇>_<시각>/` 에 백업해요 (봇마다 최근 10개 유지).
4. `.new` 로 복사한 뒤 `mv` 로 한 번에 바꿔요 (cron 이 도는 중이어도 반쯤 바뀐 파일이 안 생겨요).
5. VERSION 을 보여주고, 봇은 `check`, 봇보드는 재시작 후 `healthz` 버전을 확인해요.

**절대 건드리지 않는 것:** `config.json`, `.env`(키·토큰), `botboard.json`, `state*.json`, 일지 CSV, `logs/`, `.venv/`, `plans/`, crontab.

## 문제가 생기면

```bash
~/tradingbot-futures/update.sh rollback scalp            # 마지막 업데이트 전 코드로
~/tradingbot-futures/update.sh backups                   # 백업 목록
~/tradingbot-futures/update.sh rollback scalp scalp_20261101_101500   # 특정 백업으로
~/tradingbot-futures/update.sh status                    # 서버/저장소 버전 비교
```

롤백하면 그 봇은 **새 수정이 올라올 때까지** 자동으로 다시 업데이트되지 않아요(보류). 바로 다시 적용하려면 `update.sh scalp --force`.

## 규칙
- 서버의 `~/tradingbot-futures` 안 파일은 직접 고치지 마세요 (update.sh 가 멈춰요). 고칠 건 피코에게 말하면 저장소에 올려요.
- 서버는 **읽기 전용** 배포 키로만 받아와요. 서버에서 저장소로 올리는 건 불가능해요.
- 처음 설치(새 봇 추가, cron 등록)는 각 폴더의 `setup.sh` 로 해요. update.sh 는 이미 설치된 봇의 코드만 바꿔요.
- 저장소에서 지워진 파일은 서버에서 자동으로 지우지 않아요.
