#!/usr/bin/env python3
"""Steady options paper-trading bot core for make.fun predicted-options race.

Design goal: the race scores MPPM(gamma=10), which heavily penalises large
swings, and paid places must beat cash (score > 0). So this bot prefers
doing nothing over a marginal trade: tiny defined-risk positions, strict
liquidity/spread filters, hard daily loss stop, and a cap on concurrent
risk. It is options-only by construction.

Safety: dry-run by default. This module never reads API keys from files,
never commits secrets, and makes no network calls. A live adapter for
predicted.gg must be wired in only after the account owner confirms
registration/binding, and must tag >=80% of accepted orders
``mf1.<commit8>.<n>`` (see ``order_tag``).
"""
from __future__ import annotations

import json
import math
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Quote:
    symbol: str          # underlying, e.g. "SPY"
    kind: str            # "call" | "put"  (options only)
    strike: float
    spot: float
    bid: float
    ask: float
    delta: float         # signed
    iv: float            # implied vol, annualised decimal
    days_to_expiry: float
    open_interest: int

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2.0

    @property
    def spread_pct(self) -> float:
        return (self.ask - self.bid) / self.mid if self.mid > 0 else math.inf

    @property
    def moneyness(self) -> float:
        return self.strike / self.spot if self.spot > 0 else math.inf


@dataclass
class RiskLimits:
    max_risk_per_trade_pct: float = 0.005   # 0.5% of equity max loss/trade
    max_total_risk_pct: float = 0.02        # 2% concurrent defined risk
    daily_loss_stop_pct: float = 0.01       # stop for the day at -1%
    max_spread_pct: float = 0.08
    min_open_interest: int = 200
    min_days_to_expiry: float = 2.0
    max_days_to_expiry: float = 21.0
    target_abs_delta: float = 0.20          # far OTM short leg of a spread
    max_trades_per_day: int = 4


@dataclass
class Position:
    symbol: str
    kind: str
    short_strike: float
    long_strike: float
    credit: float        # net credit per share received
    contracts: int
    multiplier: int = 100

    @property
    def width(self) -> float:
        return abs(self.long_strike - self.short_strike)

    @property
    def max_loss(self) -> float:
        return max(0.0, (self.width - self.credit)) * self.multiplier * self.contracts

    @property
    def max_profit(self) -> float:
        return self.credit * self.multiplier * self.contracts

    def exit_signal(self, current_value: float) -> str | None:
        """current_value: cost per share to close the spread now."""
        if current_value <= 0.5 * self.credit:
            return "take_profit_50pct"
        if current_value >= 2.0 * self.credit:
            return "stop_loss_2x_credit"
        return None


def order_tag(commit8: str, n: int) -> str:
    """Race order tag required on >=80% of accepted orders."""
    c = "".join(ch for ch in commit8.lower() if ch.isalnum())[:8]
    if len(c) != 8 or n < 0:
        raise ValueError("need 8-char commit prefix and n >= 0")
    return f"mf1.{c}.{n}"


def liquid(q: Quote, lim: RiskLimits) -> bool:
    return (
        q.kind in ("call", "put")
        and q.bid > 0 and q.ask > q.bid
        and q.spread_pct <= lim.max_spread_pct
        and q.open_interest >= lim.min_open_interest
        and lim.min_days_to_expiry <= q.days_to_expiry <= lim.max_days_to_expiry
    )


def pick_credit_spread(quotes: list[Quote], equity: float,
                       lim: RiskLimits = RiskLimits()) -> Position | None:
    """Pick one defined-risk credit spread, or None (cash beats a bad trade).

    Short leg near |delta|~0.20, long leg further OTM as protection.
    Requires credit >= 12% of width so risk:reward is not hopeless, and
    sizes contracts so max loss stays within the per-trade cap.
    """
    if equity <= 0:
        return None
    cands = [q for q in quotes if liquid(q, lim)]
    best: tuple[float, Position] | None = None
    for short in cands:
        if abs(abs(short.delta) - lim.target_abs_delta) > 0.10:
            continue
        for long in cands:
            if (long.symbol, long.kind) != (short.symbol, short.kind):
                continue
            further_otm = (long.strike < short.strike) if short.kind == "put" \
                else (long.strike > short.strike)
            if not further_otm:
                continue
            width = abs(long.strike - short.strike)
            if width <= 0 or width > 0.05 * short.spot:
                continue
            # Conservative fills: sell at bid, buy at ask.
            credit = short.bid - long.ask
            if credit < 0.12 * width or credit <= 0:
                continue
            max_loss_one = (width - credit) * 100
            contracts = int((equity * lim.max_risk_per_trade_pct) // max_loss_one)
            if contracts < 1:
                continue
            pos = Position(short.symbol, short.kind, short.strike,
                           long.strike, round(credit, 4), contracts)
            score = credit / width - short.spread_pct  # richer + tighter wins
            if best is None or score > best[0]:
                best = (score, pos)
    return best[1] if best else None


@dataclass
class DayState:
    equity_start: float
    pnl_today: float = 0.0
    trades_today: int = 0
    open_positions: list[Position] = field(default_factory=list)

    def may_trade(self, lim: RiskLimits = RiskLimits()) -> bool:
        if self.trades_today >= lim.max_trades_per_day:
            return False
        if self.pnl_today <= -lim.daily_loss_stop_pct * self.equity_start:
            return False
        open_risk = sum(p.max_loss for p in self.open_positions)
        return open_risk < lim.max_total_risk_pct * self.equity_start


def copy_predicted_json(root: Path | None = None) -> bool:
    """Entrypoint duty: copy PREDICTED.json to /output/ when present."""
    root = root or Path(__file__).resolve().parent
    src = root / "PREDICTED.json"
    if not src.exists():
        return False
    out = Path(os.environ.get("OUTPUT_DIR", "/output"))
    try:
        out.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, out / "PREDICTED.json")
        return True
    except OSError:
        return False


def demo() -> dict:
    """Offline sanity demo on synthetic quotes (no network, no keys)."""
    quotes = [
        Quote("SPY", "put", 560, 600, 1.90, 2.00, -0.20, 0.18, 10, 5000),
        Quote("SPY", "put", 555, 600, 0.98, 1.02, -0.11, 0.19, 10, 4000),
        Quote("SPY", "call", 640, 600, 0.10, 0.60, 0.05, 0.18, 10, 50),
    ]
    pos = pick_credit_spread(quotes, equity=100_000)
    return {
        "mode": "dry-run",
        "predicted_json_copied": copy_predicted_json(),
        "demo_position": None if pos is None else {
            "symbol": pos.symbol, "kind": pos.kind,
            "short_strike": pos.short_strike, "long_strike": pos.long_strike,
            "credit": pos.credit, "contracts": pos.contracts,
            "max_loss": pos.max_loss, "max_profit": pos.max_profit,
            "example_order_tag": order_tag("abcdef12", 1),
        },
    }


if __name__ == "__main__":
    print(json.dumps(demo(), indent=2))
