# 단타 ATR 익절 배수 백테스트 (서버)

`bt_scalp_atr_mult.py` 는 서버의 기존 `~/backtest_plan/` 에서 실행하세요.
박스에서는 바이낸스 공개 API 가 막히는 경우가 있어, 365일 백테스트는 서버에서 돌립니다.
`bt_common.py`, `bt_scalp.py`, `data/` 캐시를 그대로 씁니다. 봇 폴더·주문·설정은 건드리지 않습니다.

```bash
cp ~/tradingbot-futures/tools/backtest_plan/bt_scalp_atr_mult.py ~/backtest_plan/
cd ~/backtest_plan
python3 bt_scalp_atr_mult.py --selftest
mkdir -p results/scalp_atr_mult
nohup env BT_OUT=results/scalp_atr_mult python3 bt_scalp_atr_mult.py --days 365 > results/scalp_atr_mult/run.log 2>&1 &
tail -f results/scalp_atr_mult/run.log
# 확인
ls -la ~/backtest_plan/results/scalp_atr_mult/
cat ~/backtest_plan/results/scalp_atr_mult/scalp_summary.md
```

결과: `scalp_summary.md`, `scalp_trades.csv` (세 배수 한 행), `scalp_trades_atr10.csv`, `scalp_trades_atr.csv`, `scalp_trades_atr15.csv`.
처음이면 캔들 다운로드 때문에 수십 분이 걸릴 수 있고, 두 번째부터는 `data/` 캐시로 빨라요.
