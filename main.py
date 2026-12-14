#!/usr/bin/env python3
"""Launch-momentum paper bot for the pump.fun replay harness (agent-fun/replay/v2).

Idea, in one paragraph: most fresh bonding curves die quietly, but a curve that
quickly pulls in a few SOL from several distinct non-creator wallets, without
the creator dumping and without the price having already run far from its
create price, has shown real demand. This bot buys a small fixed slice at that
moment, then lets a trailing stop decide the exit: it rides while the position's
close-out value keeps making new highs and sells the whole position once that
value falls a quarter below its peak. A creator sell, a hard stop, or a time
stop also end the trade. Everything is integer arithmetic over the event
stream, so two runs on the same data produce byte-identical orders.

Wire protocol (implemented here, standard library only): read newline-delimited
JSON on stdin -- one "hello", then "batch" messages, then "done" -- and answer
each batch with exactly one {"type":"reply","seq":...,"orders":[...]} line on
stdout. u64 amounts travel as decimal strings.
"""

import json
import sys

SOL = 1_000_000_000

# --- strategy constants (lamports unless noted) -----------------------------
MAIN_STAKE = SOL // 20            # 0.05 SOL per momentum entry
PROBE_STAKE = SOL // 100          # 0.01 SOL per fallback probe entry
MAIN_TRIGGER_REAL = 5 * SOL       # real SOL reserve that proves demand
PROBE_TRIGGER_REAL = SOL          # lower bar, only used if entries lag
MAX_PRICE_RISE_NUM = 3            # entry price at most 3/2 of the create price
MAX_PRICE_RISE_DEN = 2
MIN_OUTSIDE_BUYERS = 2            # distinct non-creator buyers required
MAX_COIN_AGE_SLOTS = 600          # only young curves qualify
MAX_EXPOSURE = 3 * SOL            # ceiling on summed position cost
TRAIL_KEEP_NUM = 3                # exit below 3/4 of peak close value (-25%)
TRAIL_KEEP_DEN = 4
HARD_STOP_KEEP_NUM = 13           # exit below 13/20 of cost (-35%)
HARD_STOP_KEEP_DEN = 20
TIME_STOP_SLOTS = 2400            # ~16 minutes at 0.4s slots
STALE_PEAK_SLOTS = 1200           # no new peak for this long: take the exit
BUY_SLIPPAGE_BPS = 500
SELL_SLIPPAGE_BPS = 1000
GUARDRAIL_TRIPS = 20              # round trips the rules ask for
DRAWDOWN_HALT_NUM = 13            # stop opening below 13/20 of peak equity
DRAWDOWN_HALT_DEN = 20


class Curve:
    """Latest known state of one bonding curve plus who has traded it."""

    __slots__ = (
        "mint", "born_slot", "creator", "create_vq", "create_vt",
        "vq", "vt", "real_q", "buyers", "creator_sold", "complete",
        "decided",
    )

    def __init__(self, mint, slot):
        self.mint = mint
        self.born_slot = slot
        self.creator = None
        self.create_vq = 0
        self.create_vt = 0
        self.vq = 0
        self.vt = 0
        self.real_q = 0
        self.buyers = set()
        self.creator_sold = False
        self.complete = False
        self.decided = False  # already entered, or ruled out for good


class Position:
    """A held mint: when we got in and the best close value seen since."""

    __slots__ = ("entered_slot", "peak_value", "peak_slot", "selling")

    def __init__(self, slot):
        self.entered_slot = slot
        self.peak_value = 0
        self.peak_slot = slot
        self.selling = False


class Bot:
    def __init__(self, hello):
        self.caps = hello["caps"]
        fees = hello["fees"]
        self.tx_fee = int(fees["base_fee_lamports"]) + int(fees["priority_fee_lamports"])
        self.cash = int(hello["capital"]["lamports"])
        self.curves = {}
        self.holdings = {}          # mint -> (token_amount, cost_lamports)
        self.positions = {}         # mint -> Position
        self.pending = {}           # client_id -> order dict
        self.order_counter = 0
        self.first_slot = None
        self.slot = 0
        self.buys_filled = 0        # entries of at least probe size that filled
        self.peak_equity = self.cash

    # -- bookkeeping ---------------------------------------------------------
    def curve_for(self, mint, slot):
        curve = self.curves.get(mint)
        if curve is None:
            curve = Curve(mint, slot)
            self.curves[mint] = curve
        return curve

    def fold_batch(self, batch):
        self.slot = batch["slot"]
        if self.first_slot is None:
            self.first_slot = self.slot
        for fill in batch["fills"]:
            order = self.pending.pop(fill["client_id"], None)
            if order is None:
                continue
            if fill.get("status") == "filled" and order["side"] == "buy":
                if int(order["quote_lamports"]) >= PROBE_STAKE:
                    self.buys_filled += 1
                if order["mint"] not in self.positions:
                    self.positions[order["mint"]] = Position(self.slot)
            if order["side"] == "sell":
                pos = self.positions.get(order["mint"])
                if pos is not None:
                    pos.selling = fill.get("status") != "filled"
        account = batch["account"]
        self.cash = int(account["cash_lamports"])
        self.holdings = {}
        for row in account["positions"]:
            tokens = int(row["token_amount"])
            if tokens > 0:
                self.holdings[row["mint"]] = (tokens, int(row["cost_lamports"]))
                if row["mint"] not in self.positions:
                    self.positions[row["mint"]] = Position(self.slot)
        for mint in list(self.positions):
            if mint not in self.holdings and not self._buy_pending(mint):
                del self.positions[mint]
        for mark in batch["marks"]:
            curve = self.curve_for(mark["mint"], mark["slot"])
            curve.vq = int(mark["virtual_quote_reserves"])
            curve.vt = int(mark["virtual_token_reserves"])
            curve.real_q = int(mark["real_quote_reserves"])
        touched = []
        for event in batch["events"]:
            kind = event["event"]
            mint = event["mint"]
            if kind == "CreateEvent":
                curve = self.curve_for(mint, event["slot"])
                curve.born_slot = event["slot"]
                curve.creator = event.get("creator") or event.get("user")
                curve.create_vq = int(event["virtual_quote_reserves"])
                curve.create_vt = int(event["virtual_token_reserves"])
                curve.vq = curve.create_vq
                curve.vt = curve.create_vt
                curve.real_q = 0
            elif kind == "TradeEvent":
                curve = self.curve_for(mint, event["slot"])
                curve.vq = int(event["virtual_quote_reserves"])
                curve.vt = int(event["virtual_token_reserves"])
                curve.real_q = int(event["real_quote_reserves"])
                user = event.get("user")
                if event.get("is_buy"):
                    if user and user != curve.creator:
                        curve.buyers.add(user)
                elif user and curve.creator and user == curve.creator:
                    curve.creator_sold = True
                touched.append(mint)
            else:  # CompleteEvent
                self.curve_for(mint, event["slot"]).complete = True
        return touched

    def _buy_pending(self, mint):
        return any(o["side"] == "buy" and o["mint"] == mint for o in self.pending.values())

    def _committed(self):
        mints = set(self.holdings)
        for order in self.pending.values():
            if order["side"] == "buy":
                mints.add(order["mint"])
        return mints

    def _free_cash(self):
        free = self.cash
        for order in self.pending.values():
            free -= self.tx_fee
            if order["side"] == "buy":
                free -= int(order["quote_lamports"])
        return free

    def _exposure(self):
        total = sum(cost for _, cost in self.holdings.values())
        for order in self.pending.values():
            if order["side"] == "buy":
                total += int(order["quote_lamports"])
        return total

    def close_value(self, mint):
        """Rough lamports from selling the whole holding into the curve now.

        Constant-product estimate on virtual reserves, shaved by ~1.25% for
        protocol plus creator fees. Only used for exit decisions, never sent.
        """
        holding = self.holdings.get(mint)
        curve = self.curves.get(mint)
        if holding is None or curve is None or curve.vt <= 0 or curve.vq <= 0:
            return 0
        tokens = holding[0]
        gross = curve.vq * tokens // (curve.vt + tokens)
        return gross * 9875 // 10000

    # -- decisions -----------------------------------------------------------
    def exits(self, budget):
        orders = []
        for mint in sorted(self.holdings):
            if len(orders) >= budget:
                break
            curve = self.curves.get(mint)
            pos = self.positions.get(mint)
            if curve is None or pos is None or pos.selling or curve.complete:
                continue
            value = self.close_value(mint)
            if value > pos.peak_value:
                pos.peak_value = value
                pos.peak_slot = self.slot
            cost = self.holdings[mint][1]
            reason = (
                curve.creator_sold
                or (pos.peak_value > 0
                    and value * TRAIL_KEEP_DEN < pos.peak_value * TRAIL_KEEP_NUM)
                or (cost > 0 and value * HARD_STOP_KEEP_DEN < cost * HARD_STOP_KEEP_NUM)
                or self.slot - pos.entered_slot >= TIME_STOP_SLOTS
                or self.slot - pos.peak_slot >= STALE_PEAK_SLOTS
            )
            if reason:
                pos.selling = True
                orders.append(self._order("sell", mint, self.holdings[mint][0],
                                          SELL_SLIPPAGE_BPS))
        return orders

    def _price_ok(self, curve):
        if curve.create_vq <= 0 or curve.create_vt <= 0 or curve.vt <= 0:
            return False
        # (vq/vt) <= (3/2) * (create_vq/create_vt), cross-multiplied.
        left = curve.vq * curve.create_vt * MAX_PRICE_RISE_DEN
        right = curve.create_vq * curve.vt * MAX_PRICE_RISE_NUM
        return left <= right

    def _probe_mode(self):
        """True when entry pace lags the 20-round-trip guardrail.

        The window runs about 54k slots. If a third of it has passed with
        fewer than a third of the needed entries filled, lower the bar to
        small probes so the guardrail is met even in a quiet market.
        """
        if self.buys_filled >= GUARDRAIL_TRIPS or self.first_slot is None:
            return False
        elapsed = self.slot - self.first_slot
        if elapsed > 36000:
            return self.buys_filled < GUARDRAIL_TRIPS
        if elapsed > 18000:
            return self.buys_filled < GUARDRAIL_TRIPS // 2
        return False

    def entries(self, touched, budget):
        orders = []
        if budget <= 0:
            return orders
        equity = self.cash + sum(self.close_value(m) for m in self.holdings)
        if equity > self.peak_equity:
            self.peak_equity = equity
        if equity * DRAWDOWN_HALT_DEN < self.peak_equity * DRAWDOWN_HALT_NUM:
            return orders  # deep drawdown: protect what is left, open nothing
        probe = self._probe_mode()
        trigger = PROBE_TRIGGER_REAL if probe else MAIN_TRIGGER_REAL
        stake = PROBE_STAKE if probe else MAIN_STAKE
        committed = self._committed()
        free = self._free_cash()
        exposure = self._exposure()
        seen = set()
        for mint in touched:
            if len(orders) >= budget:
                break
            if mint in seen:
                continue
            seen.add(mint)
            curve = self.curves.get(mint)
            if curve is None or curve.decided or curve.complete:
                continue
            if self.slot - curve.born_slot > MAX_COIN_AGE_SLOTS:
                curve.decided = True
                continue
            if curve.real_q < trigger:
                continue  # may still get there while young; keep watching
            # The trigger is met: judge the coin once, now.
            curve.decided = True
            if curve.creator_sold or len(curve.buyers) < MIN_OUTSIDE_BUYERS:
                continue
            if not self._price_ok(curve):
                continue
            if mint in committed:
                continue
            if len(committed) >= self.caps["max_open_positions"]:
                continue
            cap = curve.real_q * self.caps["max_order_bps_of_real_reserve"] // 10000
            amount = min(stake, cap)
            if amount < PROBE_STAKE:
                continue
            if free < amount + self.tx_fee or exposure + amount > MAX_EXPOSURE:
                continue
            orders.append(self._order("buy", mint, amount, BUY_SLIPPAGE_BPS))
            committed.add(mint)
            free -= amount + self.tx_fee
            exposure += amount
        return orders

    def _order(self, side, mint, amount, slippage_bps):
        self.order_counter += 1
        key = "quote_lamports" if side == "buy" else "token_amount"
        order = {
            "side": side,
            "client_id": "b%d" % self.order_counter,
            "mint": mint,
            key: str(amount),
            "max_slippage_bps": slippage_bps,
        }
        self.pending[order["client_id"]] = order
        return order

    def on_batch(self, batch):
        touched = self.fold_batch(batch)
        budget = self.caps["max_orders_per_batch"]
        orders = self.exits(budget)
        orders += self.entries(touched, budget - len(orders))
        return orders


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch":
            orders = bot.on_batch(msg) if bot is not None else []
            out.write(json.dumps(
                {"type": "reply", "seq": msg["seq"], "orders": orders},
                separators=(",", ":"),
            ) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
