# 단타 저널 ATR 익절 배수 그림자 (1.00 / 1.25 / 1.50)

실주문 익절(B)은 그대로입니다: 진입 + 1.25×ATR1h, 최소 +2%. 이 도구는 주문을 넣지 않습니다.

이 폴더의 스크립트는 어시스턴트 박스의 `crypto-watcher/scalp/` 에서 돌아요 (저널이 거기 있습니다).
저장소 사본은 버전 관리용입니다. 박스에서 쓸 때는 `crypto-watcher/scalp/` 쪽이 실제 실행본입니다.

```bash
# 박스
cd /workspace/crypto-watcher/scalp
python3 atr_eval.py --selftest
python3 atr_eval.py                 # tp_atr10/15 계산, 미결·과거 행 채움 (백필은 atr10_src=backfill)
python3 atr_mult_report.py          # 11/2 이후, 11/20 16시 전환 이후 비교
python3 atr_mult_report.py --out /workspace/backtest_plan/results/scalp_atr_mult
```

서버 `~/backtest_plan/results/scalp_atr_mult/` 에 남기려면, 아래 파일을 그 폴더에 복사하세요.
`journal_compare.md`, `journal_trades.csv` (리포트 `--out` 이 만듭니다).
이미 `scalp_summary.md` 가 있으면 저널 비교 섹션을 덧붙입니다.
