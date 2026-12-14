#!/usr/bin/env python3
"""Paper-trading bot for the pump.fun 6-hour replay (agent-fun/replay/v2).

Protocol: the harness sends one hello line, then batch lines (each with a
seq, a slot, fills, the account, marks and events), then done. For every
batch this bot answers exactly one reply line echoing the seq, carrying its
orders list. All amounts are lamports / raw token units as decimal strings.

Strategy in one paragraph: watch freshly created curves; when a young coin
has attracted real SOL, several distinct non-creator buyers, no creator
sell, and its price has not already run far above the create price, buy a
small fixed stake (bounded by the per-order reserve cap). Exit the whole
position on a trailing stop from the peak marked value, a hard stop, a
creator sell, or a time stop. A pacing probe keeps the round-trip count
moving toward the guardrail when strong setups are scarce, and new entries
halt if marked equity draws down too far from its peak. Everything is
deterministic integer arithmetic; malformed lines are skipped, never fatal.
"""

import json
import sys

SOL = 1_000_000_000
STAKE = 40_000_000            # 0.04 SOL per conviction entry
PROBE = 12_000_000            # 0.012 SOL pacing probe (above the 0.01 floor)
MIN_ORDER = 10_000_000        # guardrail round-trip floor
TRIGGER_REAL = 4 * SOL        # real SOL reserve that proves demand
PROBE_REAL = 3 * SOL // 2     # weaker reserve allowed for probes
MAX_AGE_SLOTS = 900           # only judge coins this young
MAX_PRICE_NUM, MAX_PRICE_DEN = 27, 20   # entry price <= 1.35x create price
MIN_BUYERS = 3                # distinct non-creator buyers before entry
MAX_EXPOSURE = 3 * SOL        # total cost of open positions
TRAIL_NUM, TRAIL_DEN = 39, 50           # sell at 78% of peak value
TRAIL_ARM_NUM, TRAIL_ARM_DEN = 5, 4     # trailing arms once peak >= 1.25x cost
STOP_NUM, STOP_DEN = 13, 20             # hard stop at 65% of cost
HOLD_SLOTS = 3_000            # time stop
STALE_SLOTS = 1_500           # exit a loser whose peak is this old
DRAWDOWN_HALT_NUM, DRAWDOWN_HALT_DEN = 13, 20  # halt entries at 65% of peak equity
PACE_SLOTS = 1_800            # aim for one round trip per this many slots
BUY_SLIPPAGE_BPS = 2_500
SELL_SLIPPAGE_BPS = 5_000


def as_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class Coin:
    __slots__ = ("mint", "born_slot", "creator", "create_vq", "create_vt",
                 "vq", "vt", "real_sol", "buyers", "creator_sold",
                 "complete", "judged", "peak_value", "peak_slot",
                 "entry_slot")

    def __init__(self, mint, slot):
        self.mint = mint
        self.born_slot = slot
        self.creator = None
        self.create_vq = 0
        self.create_vt = 0
        self.vq = 0
        self.vt = 0
        self.real_sol = 0
        self.buyers = set()
        self.creator_sold = False
        self.complete = False
        self.judged = False
        self.peak_value = 0
        self.peak_slot = slot
        self.entry_slot = None

    def marked_value(self, tokens):
        """Lamport value of `tokens` at the latest virtual reserves."""
        if tokens <= 0 or self.vt <= 0 or self.vq <= 0:
            return 0
        return tokens * self.vq // self.vt

    def price_ran_too_far(self):
        """True when spot price is above 1.35x the create price."""
        if self.create_vq <= 0 or self.create_vt <= 0 or self.vt <= 0:
            return True
        # vq/vt > (27/20) * create_vq/create_vt, cross-multiplied.
        left = self.vq * self.create_vt * MAX_PRICE_DEN
        right = MAX_PRICE_NUM * self.create_vq * self.vt
        return left > right


class Bot:
    def __init__(self, hello):
        caps = hello.get("caps") or {}
        fees = hello.get("fees") or {}
        self.max_positions = as_int(caps.get("max_open_positions"), 5) or 5
        self.max_orders = as_int(caps.get("max_orders_per_batch"), 16) or 16
        self.order_bps = as_int(caps.get("max_order_bps_of_real_reserve"), 100)
        self.tx_fee = (as_int(fees.get("base_fee_lamports"), 5_000)
                       + as_int(fees.get("priority_fee_lamports"), 100_000))
        self.cash = as_int((hello.get("capital") or {}).get("lamports"),
                           10 * SOL)
        self.coins = {}
        self.positions = {}       # mint -> (tokens, cost_lamports)
        self.pending = {}         # client_id -> order dict
        self.next_id = 1
        self.first_slot = None
        self.peak_equity = self.cash
        self.round_trips = 0
        self.ever_held = set()

    # -- state folding -----------------------------------------------------
    def coin(self, mint, slot):
        c = self.coins.get(mint)
        if c is None:
            c = Coin(mint, slot)
            self.coins[mint] = c
        return c

    def fold_event(self, e, slot):
        mint = e.get("mint")
        if not isinstance(mint, str) or not mint:
            return
        kind = e.get("event")
        eslot = as_int(e.get("slot"), slot)
        if kind == "CreateEvent":
            c = self.coin(mint, eslot)
            c.born_slot = eslot
            c.creator = e.get("creator") or e.get("user")
            c.create_vq = as_int(e.get("virtual_sol_reserves"))
            c.create_vt = as_int(e.get("virtual_token_reserves"))
            c.vq, c.vt = c.create_vq, c.create_vt
            c.real_sol = as_int(e.get("real_sol_reserves"))
        elif kind == "TradeEvent":
            c = self.coin(mint, eslot)
            c.vq = as_int(e.get("virtual_sol_reserves"), c.vq)
            c.vt = as_int(e.get("virtual_token_reserves"), c.vt)
            c.real_sol = as_int(e.get("real_sol_reserves"), c.real_sol)
            if c.creator is None:
                c.creator = e.get("creator")
            user = e.get("user")
            if e.get("is_buy"):
                if user and user != c.creator:
                    c.buyers.add(user)
            elif user and c.creator and user == c.creator:
                c.creator_sold = True
        elif kind == "CompleteEvent":
            self.coin(mint, eslot).complete = True

    def fold_batch(self, batch):
        slot = as_int(batch.get("slot"))
        if self.first_slot is None:
            self.first_slot = slot
        for f in batch.get("fills") or []:
            if isinstance(f, dict):
                self.pending.pop(f.get("client_id"), None)
        account = batch.get("account") or {}
        self.cash = as_int(account.get("cash_lamports"), self.cash)
        held_before = set(self.positions)
        self.positions = {}
        for p in account.get("positions") or []:
            if not isinstance(p, dict):
                continue
            tokens = as_int(p.get("token_amount"))
            if tokens > 0 and isinstance(p.get("mint"), str):
                self.positions[p["mint"]] = (tokens,
                                              as_int(p.get("cost_lamports")))
        for mint in held_before - set(self.positions):
            if mint in self.ever_held:
                self.round_trips += 1
                self.ever_held.discard(mint)
        self.ever_held |= set(self.positions)
        for m in batch.get("marks") or []:
            if isinstance(m, dict) and isinstance(m.get("mint"), str):
                c = self.coin(m["mint"], as_int(m.get("slot"), slot))
                c.vq = as_int(m.get("virtual_sol_reserves"), c.vq)
                c.vt = as_int(m.get("virtual_token_reserves"), c.vt)
                c.real_sol = as_int(m.get("real_sol_reserves"), c.real_sol)
        for e in batch.get("events") or []:
            if isinstance(e, dict):
                self.fold_event(e, slot)
        return slot

    # -- helpers -----------------------------------------------------------
    def order_cap(self, c):
        if c.complete:
            return 0
        return c.real_sol * self.order_bps // 10_000

    def committed(self):
        mints = set(self.positions)
        for o in self.pending.values():
            if o["side"] == "buy":
                mints.add(o["mint"])
        return mints

    def free_cash(self):
        free = self.cash
        for o in self.pending.values():
            free -= self.tx_fee
            if o["side"] == "buy":
                free -= as_int(o["quote_lamports"])
        return free

    def equity(self):
        total = self.cash
        for mint, (tokens, cost) in self.positions.items():
            c = self.coins.get(mint)
            total += c.marked_value(tokens) if c else cost
        return total

    def make_order(self, side, mint, amount, slippage):
        cid = "b%d" % self.next_id
        self.next_id += 1
        key = "quote_lamports" if side == "buy" else "token_amount"
        order = {"side": side, "client_id": cid, "mint": mint,
                 key: str(amount), "max_slippage_bps": slippage}
        self.pending[cid] = order
        return order

    # -- decisions ---------------------------------------------------------
    def exits(self, slot, budget):
        orders = []
        pending_sells = {o["mint"] for o in self.pending.values()
                         if o["side"] == "sell"}
        for mint in sorted(self.positions):
            if len(orders) >= budget:
                break
            if mint in pending_sells:
                continue
            tokens, cost = self.positions[mint]
            c = self.coins.get(mint)
            if c is None or c.complete:
                continue
            if c.entry_slot is None:
                c.entry_slot = slot
            value = c.marked_value(tokens)
            if value > c.peak_value:
                c.peak_value, c.peak_slot = value, slot
            reason = (
                (cost > 0 and value * 2 >= cost * 5)  # lock a 2.5x win
                or c.creator_sold
                or (cost > 0 and value * STOP_DEN <= cost * STOP_NUM)
                or (c.peak_value * TRAIL_ARM_DEN >= cost * TRAIL_ARM_NUM
                    and value * TRAIL_DEN <= c.peak_value * TRAIL_NUM)
                or slot - c.entry_slot >= HOLD_SLOTS
                or (value < cost and slot - c.peak_slot >= STALE_SLOTS)
            )
            if reason and tokens > 0:
                orders.append(self.make_order("sell", mint, tokens,
                                              SELL_SLIPPAGE_BPS))
        return orders

    def entries(self, slot, budget):
        orders = []
        equity = self.equity()
        self.peak_equity = max(self.peak_equity, equity)
        if equity * DRAWDOWN_HALT_DEN < self.peak_equity * DRAWDOWN_HALT_NUM:
            return orders
        committed = self.committed()
        exposure = sum(cost for _, cost in self.positions.values())
        free = self.free_cash()
        elapsed = slot - (self.first_slot or slot)
        pace_due = elapsed >= PACE_SLOTS * (self.round_trips
                                            + len(committed) + 1)
        # Strongest real reserve first; mint breaks ties deterministically.
        ranked = sorted(self.coins.values(),
                        key=lambda c: (-c.real_sol, c.mint))
        for c in ranked:
            if len(orders) >= budget:
                break
            if c.judged or c.complete or c.mint in committed:
                continue
            if slot - c.born_slot > MAX_AGE_SLOTS or c.creator_sold:
                c.judged = True
                continue
            cap = self.order_cap(c)
            strong = (c.real_sol >= TRIGGER_REAL
                      and len(c.buyers) >= MIN_BUYERS
                      and not c.price_ran_too_far())
            probe = (pace_due and c.real_sol >= PROBE_REAL
                     and len(c.buyers) >= 2
                     and not c.price_ran_too_far())
            if not strong and not probe:
                continue
            stake = min(STAKE if strong else PROBE, cap)
            if stake < MIN_ORDER:
                continue
            c.judged = True
            if (len(committed) >= self.max_positions
                    or exposure + stake > MAX_EXPOSURE
                    or free < stake + self.tx_fee):
                continue
            orders.append(self.make_order("buy", c.mint, stake,
                                          BUY_SLIPPAGE_BPS))
            committed.add(c.mint)
            exposure += stake
            free -= stake + self.tx_fee
            c.entry_slot = slot
            c.peak_value = 0
            c.peak_slot = slot
        return orders

    def on_batch(self, batch):
        slot = self.fold_batch(batch)
        orders = self.exits(slot, self.max_orders)
        if len(orders) < self.max_orders:
            orders += self.entries(slot, self.max_orders - len(orders))
        return orders[:self.max_orders]


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch":
            if bot is None:
                bot = Bot({})
            try:
                orders = bot.on_batch(msg)
            except Exception:
                orders = []
            reply = {"type": "reply", "seq": as_int(msg.get("seq")),
                     "orders": orders}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
