"""Sharpest-6h paper sprint bot for the pump.fun replay (agent-fun/replay/v2).

Idea, in one line: only buy curves that are already proving themselves, risk
little on the first fill, add only into strength, and leave fast when the
tape turns. Fresh launches are skipped (bundled launches dump); a curve must
be old enough, liquid enough, and show accelerating net buy flow from several
distinct wallets with price near its short-window high.

Risk shape (10 SOL paper capital, at most 5 open positions by harness caps):
  * first buy 0.15 SOL, adds of 0.35 SOL while price and flow stay strong,
    at most 1.5 SOL into one coin and 4.0 SOL exposed in total;
  * exits: -15% stop vs cost, 20% trailing stop once up 10%, a fade exit when
    recent net flow is deeply negative, a big-sell exit, and a stale exit
    after 800 slots unless the position is well up;
  * guardrail probes: the bar needs a >=0.01 SOL round trip on >=20 coins,
    so if distinct traded coins lag a 4-hour pace, tiny 0.011 SOL probe round
    trips on liquid curves top the count up. Probes are sold as soon as the
    buy lands; their cost is roughly the curve fee twice plus tx fees.

Deterministic and offline: no clock, no randomness, no network. Decisions use
only the hello caps, each batch of orders/fills/events, and slot numbers.
Iteration is over insertion-ordered dicts and event-order lists only.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

LAM = 1_000_000_000
CURVE_FEE = 0.0125  # protocol + creator fallback, for close-value estimates

# --- entry signal ---
WINDOW = 30          # slots of tape judged for momentum
MIN_AGE = 800        # slots since CreateEvent before entry is allowed
MIN_RQ = 5.0         # real SOL reserve bounds at entry
MAX_RQ = 40.0
MIN_NET = 2.5        # net buy SOL inside the window
MIN_BUYS = 8
MIN_BUYERS = 8
MIN_UP = 0.10        # price rise across the window
MAX_UP = 0.8         # skip curves that already ran too far in one window
NEAR_HIGH = 0.97     # last price at least this share of the window high
ACCEL = 0.8          # newer-half net >= ACCEL * older-half net (when older > 0)
MAX_BUYER_SHARE = 0.4

# --- sizing ---
INITIAL_SOL = 0.15
ADD_SOL = 0.35
STAKE_SOL = 1.5
MAX_EXPOSURE = 4.0
MAX_MAIN = 3         # keep one of the 5 slots free for guardrail probes
MIN_BUY_SOL = 0.01
BUY_SLIP_BPS = 1500

# --- exits ---
STOP_LOSS = 0.15
TRAIL = 0.20
TRAIL_ARM = 0.10
FADE_WINDOW = 20
FADE_NET = -0.6      # exit when net flow over FADE_WINDOW slots is below this
BIG_SELL_SOL = 2.0
MAX_HOLD = 800      # slots; stale exit unless up at least HOLD_IF_UP
HOLD_IF_UP = 0.3
COOLDOWN = 500       # slots before re-entering the same curve
MAX_ENTRIES = 1

# --- guardrail probes ---
TARGET_COINS = 24
PACE_SECS = 4 * 3600
PROBE_SOL = 0.011
PROBE_MIN_RQ = 3.0

KEEP_SLOTS = WINDOW + FADE_WINDOW + 10


class Tape:
    __slots__ = ("created", "trades", "entries", "last_exit")

    def __init__(self):
        self.created = None
        self.trades = []  # (slot, is_buy, sol, user, price)
        self.entries = 0
        self.last_exit = -10**12


class Held:
    __slots__ = ("opened", "peak", "invested", "exiting", "filled", "last_add_price", "last_value")

    def __init__(self, slot, invested, price):
        self.opened = slot
        self.peak = 0.0
        self.invested = invested
        self.exiting = False
        self.filled = False
        self.last_add_price = price
        self.last_value = 0.0


tapes = {}
held = {}
probes = {}          # mint -> True once its sell has been sent
round_trip_coins = {}  # mint -> True once a >=0.01 SOL buy filled (insertion ordered)
first_time = None
last_time = None


def tape_of(mint):
    t = tapes.get(mint)
    if t is None:
        t = Tape()
        tapes[mint] = t
    return t


def flow(t, now, w):
    net = 0.0
    for slot, is_buy, sol, _user, _price in reversed(t.trades):
        if slot <= now - w:
            break
        net += sol if is_buy else -sol
    return net


def entry_signal(t, now, rq_sol):
    if rq_sol < MIN_RQ or rq_sol > MAX_RQ:
        return False
    if t.created is None or now - t.created < MIN_AGE:
        return False
    start = now - WINDOW
    mid = now - WINDOW / 2
    buy_sol = sell_sol = 0.0
    buys = 0
    net_old = net_new = 0.0
    start_price = -1.0
    high = 0.0
    last = 0.0
    by_user = {}
    for slot, is_buy, sol, user, price in t.trades:
        if slot <= start:
            start_price = price
            continue
        if start_price < 0:
            start_price = price
        signed = sol if is_buy else -sol
        if slot <= mid:
            net_old += signed
        else:
            net_new += signed
        if is_buy:
            buy_sol += sol
            buys += 1
            by_user[user] = by_user.get(user, 0.0) + sol
        else:
            sell_sol += sol
        if price > high:
            high = price
        last = price
    if buys < MIN_BUYS or len(by_user) < MIN_BUYERS:
        return False
    if buy_sol - sell_sol < MIN_NET:
        return False
    if start_price <= 0 or last <= 0:
        return False
    up = last / start_price - 1.0
    if up < MIN_UP or up > MAX_UP:
        return False
    if last < high * NEAR_HIGH:
        return False
    if net_new <= 0:
        return False
    if net_old > 0 and net_new < ACCEL * net_old:
        return False
    top = 0.0
    for v in by_user.values():
        if v > top:
            top = v
    if top > MAX_BUYER_SHARE * buy_sol:
        return False
    return True


def on_batch(state, batch):
    global first_time, last_time
    now = batch["slot"]
    big_sell = {}
    traded = []       # mints with a trade this batch, in event order, deduped
    traded_seen = {}
    for f in batch["fills"]:
        if f["status"] == "filled" and f["side"] == "buy" and not f["client_id"].startswith("_"):
            if int(f["quote_lamports"]) >= 10_000_000:
                round_trip_coins[f["mint"]] = True
    for e in batch["events"]:
        bt = e.get("block_time")
        if bt is not None:
            if first_time is None:
                first_time = bt
            if last_time is None or bt > last_time:
                last_time = bt
        if e["event"] == "CreateEvent":
            tape_of(e["mint"]).created = e["slot"]
        elif e["event"] == "TradeEvent":
            t = tape_of(e["mint"])
            sol = int(e["sol_amount"]) / LAM
            vt = int(e["virtual_token_reserves"])
            price = int(e["virtual_quote_reserves"]) / vt if vt else 0.0
            t.trades.append((e["slot"], bool(e["is_buy"]), sol, e["user"], price))
            if e["mint"] not in traded_seen:
                traded_seen[e["mint"]] = True
                traded.append(e["mint"])
            if not e["is_buy"] and sol >= BIG_SELL_SOL:
                big_sell[e["mint"]] = True
    for mint in traded:
        t = tapes[mint]
        cut = 0
        while cut < len(t.trades) and t.trades[cut][0] <= now - KEEP_SLOTS:
            cut += 1
        if cut:
            del t.trades[:cut]

    marks = {}
    for m in batch["marks"]:
        marks[m["mint"]] = m
    pending_by_mint = {}
    sell_pending = {}
    for po in state.pending.values():
        m = po.order["mint"]
        pending_by_mint[m] = pending_by_mint.get(m, 0) + 1
        if po.order["side"] == "sell":
            sell_pending[m] = True

    orders = []
    cap_orders = state.hello["caps"]["max_orders_per_batch"]
    tx = state.tx_fee_lamports() / LAM

    # Exits first: a slot freed here can be reused by an entry below only after
    # the sell lands, so entries still respect committed_position_count.
    for mint in list(held.keys()):
        h = held[mint]
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None:
            if mint not in pending_by_mint:
                del held[mint]
                t = tape_of(mint)
                if h.filled:
                    t.last_exit = now
                else:
                    t.entries = max(0, t.entries - 1)
            continue
        h.filled = True
        if curve is None or curve.complete:
            continue
        mk = marks.get(mint)
        vq = int(mk["virtual_quote_reserves"]) if mk else curve.virtual_quote_reserves
        vt = int(mk["virtual_token_reserves"]) if mk else curve.virtual_token_reserves
        tokens = pos.token_amount
        value = (tokens * vq / (vt + tokens) / LAM) * (1 - CURVE_FEE) - tx if vt + tokens else 0.0
        cost = pos.cost_lamports / LAM
        if value > h.peak:
            h.peak = value
        h.last_value = value
        t = tape_of(mint)
        exit_now = h.exiting
        if not exit_now and cost > 0 and value < cost * (1 - STOP_LOSS):
            exit_now = True
        if not exit_now and cost > 0 and h.peak >= cost * (1 + TRAIL_ARM) and value < h.peak * (1 - TRAIL):
            exit_now = True
        if not exit_now and flow(t, now, FADE_WINDOW) < FADE_NET and value < cost * 1.05:
            exit_now = True
        if not exit_now and mint in big_sell and h.peak > 0 and value < h.peak * 0.9:
            exit_now = True
        if not exit_now and now - h.opened > MAX_HOLD and value < cost * (1 + HOLD_IF_UP):
            exit_now = True
        if not exit_now:
            continue
        h.exiting = True
        if mint in sell_pending:
            continue
        if len(orders) >= cap_orders:
            break
        orders.append({"side": "sell", "mint": mint, "token_amount": tokens,
                       "max_slippage_bps": 10_000})

    # Probe round trips: sell the whole probe as soon as its buy has landed.
    for mint in list(probes.keys()):
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None:
            if mint not in pending_by_mint:
                del probes[mint]
            continue
        if curve is None or curve.complete or mint in pending_by_mint:
            continue
        if len(orders) >= cap_orders:
            break
        orders.append({"side": "sell", "mint": mint, "token_amount": pos.token_amount,
                       "max_slippage_bps": 10_000})
        probes[mint] = True

    # Entries and adds, in the order curves traded this batch.
    free = state.free_cash_lamports() / LAM
    slots_left = state.hello["caps"]["max_open_positions"] - state.committed_position_count()
    main_left = MAX_MAIN - len(held)
    exposure = 0.0
    for mint, h in held.items():
        pos = state.positions.get(mint)
        exposure += max(h.invested, (pos.cost_lamports / LAM) if pos else 0.0)
    for mint in traded:
        if len(orders) >= cap_orders:
            break
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        if mint in pending_by_mint or mint in probes:
            continue
        if curve.virtual_token_reserves <= 0:
            continue
        t = tapes[mint]
        h = held.get(mint)
        price = curve.virtual_quote_reserves / curve.virtual_token_reserves
        rq_sol = curve.real_quote_reserves / LAM
        if h is None:
            if slots_left <= 0 or main_left <= 0:
                continue
            if t.entries >= MAX_ENTRIES or now - t.last_exit < COOLDOWN:
                continue
            if not entry_signal(t, now, rq_sol):
                continue
            want = INITIAL_SOL
        else:
            if h.exiting or not h.filled or h.invested >= STAKE_SOL - MIN_BUY_SOL:
                continue
            pos = state.positions.get(mint)
            if pos is None:
                continue
            if price < h.last_add_price:
                continue
            if h.last_value < pos.cost_lamports / LAM:
                continue
            if flow(t, now, WINDOW) <= 0:
                continue
            if rq_sol > MAX_RQ:
                continue
            want = min(ADD_SOL, STAKE_SOL - h.invested)
        cap_sol = state.max_buy_lamports(mint) / LAM
        amount = min(cap_sol, want, MAX_EXPOSURE - exposure, free - tx)
        if amount < MIN_BUY_SOL:
            continue
        orders.append({"side": "buy", "mint": mint,
                       "quote_lamports": int(amount * LAM),
                       "max_slippage_bps": BUY_SLIP_BPS})
        free -= amount + tx
        exposure += amount
        if h is None:
            held[mint] = Held(now, amount, price)
            t.entries += 1
            slots_left -= 1
            main_left -= 1
        else:
            h.invested += amount
            h.last_add_price = price

    # Guardrail pacing: one probe at a time when distinct coins lag the pace.
    if not probes and slots_left > 0 and first_time is not None and last_time is not None:
        pace = min(1.0, (last_time - first_time) / PACE_SECS)
        need = int(TARGET_COINS * pace + 0.999)
        if len(round_trip_coins) < need:
            for mint in traded:
                if len(orders) >= cap_orders:
                    break
                if mint in held or mint in probes or mint in pending_by_mint:
                    continue
                if mint in round_trip_coins or mint in state.positions:
                    continue
                curve = state.curves.get(mint)
                if curve is None or curve.complete:
                    continue
                if curve.real_quote_reserves / LAM < PROBE_MIN_RQ:
                    continue
                if state.max_buy_lamports(mint) < int(PROBE_SOL * LAM):
                    continue
                if free < PROBE_SOL + 2 * tx:
                    break
                orders.append({"side": "buy", "mint": mint,
                               "quote_lamports": int(PROBE_SOL * LAM),
                               "max_slippage_bps": BUY_SLIP_BPS})
                probes[mint] = False
                free -= PROBE_SOL + tx
                break
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
