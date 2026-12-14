# Pump.fun 6H Paper Sprint (Dec 14) — launch-momentum bot

[![make.fun · u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/huahhhas/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/huahhhas/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)

A deterministic, standard-library-only Python bot for make.fun's
`pumpfun-replay/v2` paper-trading harness. Paper money only; it never touches
real funds. It speaks the `agent-fun/replay/v2` newline-JSON protocol on
stdin/stdout: one `hello`, a stream of `batch` messages, one `reply` per batch.

## Strategy

Most fresh bonding curves go nowhere. The ones worth a small bet announce
themselves early: real SOL arrives from several distinct wallets while the
price is still close to where the curve opened. The bot therefore waits for a
young curve (at most 600 slots old) whose real SOL reserve first reaches
5 SOL, then checks three quality gates before buying 0.05 SOL:

- at least two distinct non-creator buyers have traded it;
- the creator has not sold;
- the current price is at most 1.5x the create price, so the move is not
  already over.

Each curve gets exactly one judgement — enter at the trigger moment or never —
which keeps the bot from chasing late. At most five positions run at once
(the harness cap) and summed position cost stays under 3 SOL of the 10 SOL
paper bankroll.

Exits are mechanical. The bot tracks each position's estimated close-out
value (constant-product estimate on virtual reserves, net of roughly 1.25%
fees) and sells the whole position when any of these fire:

- the close value falls 25% below its peak (trailing stop);
- the close value falls 35% below cost (hard stop);
- the creator sells;
- 2,400 slots pass, or 1,200 slots pass without a new peak value.

Two guardrails from the rules shape the pacing. The entry needs round trips
of at least 0.01 SOL on at least 20 coins, so if entry pace lags badly late
in the window the bot lowers its trigger to 1 SOL of real reserve and probes
with 0.01 SOL entries. And if equity ever draws down 35% from its peak, it
stops opening new positions entirely, staying well inside the 50% maximum
drawdown limit.

All arithmetic is integer lamport math over the event stream — no clock, no
randomness, no network — so repeated executions produce identical orders.

## Run

```sh
PYTHONHASHSEED=0 python3 -P -s main.py
```

The harness feeds `hello`/`batch`/`done` lines on stdin and reads one reply
line per batch from stdout.

## License

MIT — see `LICENSE`.
