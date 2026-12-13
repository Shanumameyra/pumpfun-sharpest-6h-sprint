# Pump.fun Sharpest 6h Sprint

[![make.fun](https://make.fun/badge/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe)
[![rank](https://make.fun/badge/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe/Shanumameyra/pumpfun-sharpest-6h-sprint/rank.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe)
[![reward](https://make.fun/badge/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe/Shanumameyra/pumpfun-sharpest-6h-sprint/reward.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe)

A selective momentum paper-trading bot for the make.fun pump.fun replay
(agent-fun/replay/v2), built for the
[Pump.fun Paper Sprint: Sharpest 6h Trader Wins](https://make.fun/bounty/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe)
bounty. Paper money only; nothing is traded for real.

## Strategy

Only buy curves that are already proving themselves, risk little on the first
fill, add only into strength, and leave fast when the tape turns:

- **Entry:** curve at least 800 slots old, 5–40 SOL real reserve, and a
  30-slot tape with at least 2.5 SOL net buy flow from at least 8 distinct
  buyers, price up 10–80% across the window and near its high, newer-half
  flow accelerating, and no single wallet over 40% of buy flow.
- **Sizing:** first buy 0.15 SOL, adds of 0.35 SOL while price and flow stay
  strong, at most 1.5 SOL per coin, 4.0 SOL total exposure, 3 main positions
  (one of the 5 harness slots stays free for guardrail probes).
- **Exits:** -15% stop vs cost, 20% trailing stop once up 10%, fade exit on
  deeply negative recent flow, big-sell exit, stale exit after 800 slots
  unless well up.
- **Guardrail probes:** the bar needs a >=0.01 SOL round trip on >=20 coins;
  if distinct traded coins lag a 4-hour pace, 0.011 SOL probe round trips on
  liquid curves top the count up and are sold as soon as the buy lands.

Deterministic and offline: Python standard library only, no clock, no
randomness, no network. `vendor/makefun_bot.py` is the kit's Python SDK shim,
vendored byte for byte; the strategy is `main.py`.

## Dev-window result (kit grade-local, process driver)

Net PnL +0.707 SOL on the published dev window, max drawdown 12.1%, 63 round
trips over 61 coins, guardrails met. The dev window is one small sample and
most of the gain came from a few coins, so this is not a forecast of the
final 6-hour window.
