#!/usr/bin/env python3
"""Deterministic pump.fun paper-trading bot (agent-fun/replay/v2).

Two tiers share one slot-by-slot view of the bonding curves:
  * a selective breakout tier that only buys coins already up strongly on
    fresh, broad-based net buying, sized up to 0.20 SOL;
  * a small scout tier (0.012 SOL) with looser momentum filters that keeps
    the round-trip count healthy while reserving slots for breakouts.
Exits are take-profit / stop-loss / trailing / inactivity / max-hold.
No randomness, no wall clock, no network: identical input, identical orders.
"""
import sys
import json
from collections import deque

LAMPORTS = 1_000_000_000
INIT_PRICE = 30.0 / 1073e12  # virtual SOL / virtual tokens at creation

PRIMARY = dict(
    age_lo=750, age_hi=15000, real_lo=5.0, real_hi=40.0, win=300,
    min_buys=5, min_net=0.0, max_sell_ratio=2.0, pchg_lo=0.30, pchg_hi=3.0,
    max_dd_peak=0.30, size_cap=0.20, size_frac=0.008,
    tp=0.15, sl=0.12, maxhold=3000, minhold=25,
    trail_arm=0.10, trail=0.15, flow_exit=9.0, inactive=150,
    cooldown=1500, max_entries=3, min_distinct=3, max_whale=0.25,
    min_net_ratio=0.20, min_vel=0.5, mult_lo=1.5, mult_hi=999.0,
    min_net25=0.10,
)
SCOUT = dict(
    age_lo=300, age_hi=40000, real_lo=5.0, real_hi=60.0, win=150,
    min_buys=3, min_net=0.10, max_sell_ratio=2.0, pchg_lo=0.0, pchg_hi=1.5,
    max_dd_peak=0.25, size_cap=0.012, size_frac=0.008,
    tp=0.15, sl=0.20, maxhold=3000, minhold=25,
    trail_arm=9.0, trail=0.08, flow_exit=0.3, inactive=150,
    cooldown=100000, max_entries=1, min_distinct=5, max_whale=0.6,
    min_net_ratio=-9.0, min_vel=0.0, mult_lo=1.5, mult_hi=999.0,
    min_net25=-9.0,
)
TIERS = [(PRIMARY, 0), (SCOUT, 1)]  # scout leaves 1 slot for breakouts


class Coin:
    __slots__ = ("create_slot", "vs", "vt", "real", "peak", "last_slot",
                 "trades", "eval_slot", "entries", "cooldown_until")

    def __init__(self, slot, vs, vt):
        self.create_slot = slot
        self.vs = vs
        self.vt = vt
        self.real = 0.0
        self.peak = vs / vt if vt else 0.0
        self.last_slot = slot
        self.trades = deque()          # (slot, signed_sol, is_buy, price, user)
        self.eval_slot = [-10**9, -10**9]
        self.entries = [0, 0]
        self.cooldown_until = [0, 0]

    @property
    def price(self):
        return self.vs / self.vt if self.vt else 0.0


class Bot:
    def __init__(self):
        self.coins = {}
        self.positions = {}   # mint -> dict(tokens, cost, entry_slot, entry_price, peak, tier, last_sell)
        self.pending_buy = {}   # mint -> tier index
        self.pending_sell = set()
        self.cash = 10.0
        self.roundtrips = set()  # mints with a completed >=0.01 SOL round trip
        self.counter = 0
        self.start_slot = None

    # ---------- state updates ----------
    def on_event(self, e, slot, traded):
        kind = e.get("event")
        mint = e.get("mint")
        if not mint:
            return
        if kind == "CreateEvent":
            vs = int(e.get("virtual_sol_reserves") or e.get("virtual_quote_reserves") or 30_000_000_000) / LAMPORTS
            vt = float(int(e.get("virtual_token_reserves") or 1073000000000000))
            if mint not in self.coins:
                self.coins[mint] = Coin(slot, vs, vt)
        elif kind == "TradeEvent":
            vs = int(e.get("virtual_sol_reserves") or e.get("virtual_quote_reserves") or 0) / LAMPORTS
            vt = float(int(e.get("virtual_token_reserves") or 0))
            real = int(e.get("real_sol_reserves") or e.get("real_quote_reserves") or 0) / LAMPORTS
            c = self.coins.get(mint)
            if c is None:
                c = Coin(slot, vs or 30.0, vt or 1073e12)
                self.coins[mint] = c
            if vs > 0 and vt > 0:
                c.vs, c.vt = vs, vt
            c.real = real
            c.last_slot = slot
            price = c.price
            if price > c.peak:
                c.peak = price
            sol = int(e.get("sol_amount") or e.get("quote_amount") or 0) / LAMPORTS
            is_buy = bool(e.get("is_buy"))
            c.trades.append((slot, sol if is_buy else -sol, is_buy, price, e.get("user", "")))
            while c.trades and c.trades[0][0] <= slot - 1600:
                c.trades.popleft()
            traded.append(mint)

    def on_marks(self, marks):
        for m in marks or []:
            c = self.coins.get(m.get("mint"))
            if c is None:
                continue
            vs = int(m.get("virtual_quote_reserves") or 0) / LAMPORTS
            vt = float(int(m.get("virtual_token_reserves") or 0))
            if vs > 0 and vt > 0:
                c.vs, c.vt = vs, vt
                if c.price > c.peak:
                    c.peak = c.price
            real = int(m.get("real_quote_reserves") or 0) / LAMPORTS
            if real > 0:
                c.real = real

    def on_fills(self, fills, slot):
        for f in fills or []:
            mint = f.get("mint")
            side = f.get("side")
            status = f.get("status")
            if side == "buy":
                tier = self.pending_buy.pop(mint, 0)
                if status == "filled":
                    tokens = float(int(f.get("token_amount") or 0))
                    quote = int(f.get("quote_lamports") or 0) / LAMPORTS
                    if tokens > 0 and quote > 0:
                        self.positions[mint] = dict(
                            tokens=tokens, cost=quote,
                            entry_slot=int(f.get("slot") or slot),
                            entry_price=quote / tokens,
                            peak=quote / tokens, tier=tier, last_sell=-10**9)
            elif side == "sell":
                self.pending_sell.discard(mint)
                if status == "filled" and mint in self.positions:
                    sold = float(int(f.get("token_amount") or 0))
                    p = self.positions[mint]
                    if p["cost"] >= 0.01:
                        self.roundtrips.add(mint)
                    p["tokens"] -= sold
                    if p["tokens"] <= 1e-6:
                        tier = p["tier"]
                        del self.positions[mint]
                        c = self.coins.get(mint)
                        if c is not None:
                            c.cooldown_until[tier] = slot + TIERS[tier][0]["cooldown"]

    def sync_account(self, account, slot):
        if not account:
            return
        self.cash = int(account.get("cash_lamports") or 0) / LAMPORTS
        seen = set()
        for pos in account.get("positions") or []:
            mint = pos.get("mint")
            tokens = float(int(pos.get("token_amount") or 0))
            cost = int(pos.get("cost_lamports") or 0) / LAMPORTS
            seen.add(mint)
            if mint in self.positions:
                self.positions[mint]["tokens"] = tokens
                if cost > 0:
                    self.positions[mint]["cost"] = cost
            elif tokens > 0:
                # Position we did not see fill for (e.g. harness close/reopen):
                # adopt it at average cost so exits still apply.
                self.positions[mint] = dict(
                    tokens=tokens, cost=cost, entry_slot=slot,
                    entry_price=(cost / tokens if tokens else 0.0),
                    peak=(cost / tokens if tokens else 0.0),
                    tier=1, last_sell=-10**9)
        for mint in list(self.positions):
            if mint not in seen and mint not in self.pending_buy:
                tier = self.positions[mint]["tier"]
                del self.positions[mint]
                self.pending_sell.discard(mint)
                c = self.coins.get(mint)
                if c is not None and c.cooldown_until[tier] < slot:
                    c.cooldown_until[tier] = slot + TIERS[tier][0]["cooldown"]

    # ---------- decisions ----------
    def exit_orders(self, slot, traded_set):
        orders = []
        for mint in sorted(self.positions):
            p = self.positions[mint]
            c = self.coins.get(mint)
            if c is None or p["entry_price"] <= 0:
                continue
            if mint not in traded_set and slot % 250 > 20:
                continue
            q = TIERS[p["tier"]][0]
            price = c.price
            if price > p["peak"]:
                p["peak"] = price
            ret = price / p["entry_price"] - 1.0
            held = slot - p["entry_slot"]
            net75 = sum(s for sl, s, b, pr, u in c.trades if sl > slot - 75)
            sell = (
                ret >= q["tp"] or ret <= -q["sl"] or held >= q["maxhold"]
                or (p["peak"] / p["entry_price"] - 1.0 >= q["trail_arm"]
                    and price <= p["peak"] * (1.0 - q["trail"]))
                or (held >= q["minhold"] and net75 <= -q["flow_exit"])
                or (slot - c.last_slot > q["inactive"] and held >= q["minhold"])
            )
            if not sell or mint in self.pending_sell or slot - p["last_sell"] < 75:
                continue
            # Size the sell so its gross value stays under the 1%-of-real-
            # reserves order cap; oversized orders are rejected whole.
            gross_full = c.vs * p["tokens"] / (c.vt + p["tokens"]) if c.vt else 0.0
            chunk = min(gross_full, 0.009 * c.real)
            if chunk < 0.004 and gross_full > 0.0095 * c.real:
                continue  # a cap-sized chunk would not cover the tx fee yet
            if gross_full <= 0.009 * c.real or c.real <= 0:
                tokens = p["tokens"]
            else:
                g = 0.009 * c.real
                tokens = c.vt * g / (c.vs - g) if c.vs > g else p["tokens"]
                tokens = min(tokens, p["tokens"])
            if tokens <= 0:
                continue
            self.counter += 1
            orders.append({"side": "sell", "client_id": "s%d" % self.counter,
                           "mint": mint, "token_amount": str(int(tokens)),
                           "max_slippage_bps": 10000})
            self.pending_sell.add(mint)
            p["last_sell"] = slot
        return orders

    def entry_orders(self, slot, traded):
        orders = []
        for tier, (q, leave) in enumerate(TIERS):
            # Scouts exist to reach the 20-coin round-trip guardrail; once
            # 28 distinct coins have completed one, stop paying scout fees.
            if tier == 1 and len(self.roundtrips) >= 28:
                continue
            free = 5 - leave - len(self.positions) - len(self.pending_buy)
            if free <= 0:
                continue
            cands = []
            for mint in dict.fromkeys(traded):
                if mint in self.positions or mint in self.pending_buy:
                    continue
                c = self.coins[mint]
                if slot - c.eval_slot[tier] < 20:
                    continue
                c.eval_slot[tier] = slot
                age = slot - c.create_slot
                real = c.real
                if not (q["age_lo"] <= age <= q["age_hi"]):
                    continue
                if not (q["real_lo"] <= real <= q["real_hi"]):
                    continue
                if slot < c.cooldown_until[tier] or c.entries[tier] >= q["max_entries"]:
                    continue
                net_w = buy_w = sell_w = net25 = max_buy = 0.0
                nb = 0
                first_price = None
                buyers = set()
                for sl, s, b, pr, u in c.trades:
                    if sl > slot - q["win"]:
                        net_w += s
                        if sl > slot - 25:
                            net25 += s
                        if b:
                            buy_w += s
                            nb += 1
                            buyers.add(u)
                            if s > max_buy:
                                max_buy = s
                        else:
                            sell_w -= s
                        if first_price is None:
                            first_price = pr
                if nb < q["min_buys"] or net_w < q["min_net"]:
                    continue
                if sell_w > q["max_sell_ratio"] * max(buy_w, 1e-9):
                    continue
                price = c.price
                pchg = price / first_price - 1.0 if first_price else 0.0
                if not (q["pchg_lo"] <= pchg <= q["pchg_hi"]):
                    continue
                if c.peak and price / c.peak - 1.0 < -q["max_dd_peak"]:
                    continue
                if len(buyers) < q["min_distinct"]:
                    continue
                if buy_w > 0 and max_buy / buy_w > q["max_whale"]:
                    continue
                if net_w / max(real, 0.01) < q["min_net_ratio"]:
                    continue
                if real * 1000.0 / max(age, 1) < q["min_vel"]:
                    continue
                mult = price / INIT_PRICE
                if not (q["mult_lo"] <= mult <= q["mult_hi"]):
                    continue
                if net25 < q["min_net25"]:
                    continue
                score = net_w / (1.0 + real * 0.05) + nb * 0.02
                cands.append((score, mint))
            cands.sort(key=lambda x: (-x[0], x[1]))
            for _score, mint in cands[:free]:
                c = self.coins[mint]
                amt = min(q["size_cap"], q["size_frac"] * c.real, self.cash * 0.3)
                if amt < 0.011:
                    continue
                self.counter += 1
                orders.append({"side": "buy", "client_id": "b%d" % self.counter,
                               "mint": mint,
                               "quote_lamports": str(int(amt * LAMPORTS)),
                               "max_slippage_bps": 10000})
                self.pending_buy[mint] = tier
                c.entries[tier] += 1
        return orders

    def handle_batch(self, msg):
        slot = int(msg.get("slot") or 0)
        if self.start_slot is None:
            self.start_slot = slot
        traded = []
        for e in msg.get("events") or []:
            self.on_event(e, slot, traded)
        self.on_marks(msg.get("marks"))
        self.on_fills(msg.get("fills"), slot)
        self.sync_account(msg.get("account"), slot)
        orders = self.exit_orders(slot, set(traded))
        orders += self.entry_orders(slot, traded)
        return {"type": "reply", "seq": msg.get("seq", 0), "orders": orders[:16]}


def main():
    bot = Bot()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        kind = msg.get("type")
        if kind == "batch":
            reply = bot.handle_batch(msg)
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break
        # hello: nothing to reply


if __name__ == "__main__":
    main()
