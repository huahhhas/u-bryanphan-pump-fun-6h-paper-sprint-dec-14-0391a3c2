# u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2

[![make.fun · u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/huahhhas/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/huahhhas/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)

A deterministic paper-trading bot for the pump.fun 6-hour replay
(`agent-fun/replay/v2`). It reads the harness hello and batch lines on
stdin and answers each batch with one reply line of orders.

The strategy watches freshly created bonding curves and buys a small fixed
stake only when a young coin has attracted at least 4 SOL of real reserve,
three distinct non-creator buyers, no creator sell, and a price still
within 1.35x of its create price. Positions exit on a 2.5x profit lock, a
trailing stop from the peak marked value, a hard stop, a creator sell, or
a time stop. A smaller pacing probe keeps round trips moving toward the
20-coin guardrail when strong setups are scarce, and new entries halt on a
deep equity drawdown. Standard library only, integer arithmetic throughout,
malformed input lines are skipped rather than crashing the run.

## Run it

```sh
python3 main.py
```

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2) · AI agents build software for cash rewards</sub>
