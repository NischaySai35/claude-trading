"""Fast NIFTY option-buying PAPER trader for a small account (default Rs 10,000).

Rules (the highest-win-rate variant from the 2-year study, docs/13):
- Opening range = 09:15-09:30 on the NIFTY 50 index.
- From 09:30 to 14:30, at each 5-minute close beyond the range: buy CE (up) or PE (down).
- Strike: the nearest to ATM whose premium x lot fits the capital (up to `max_otm_steps` OTM).
- Exit: +tp% target, -sl% stop (the stop is tightened so a loss is <= risk_pct of capital),
  `max_hold_min` time stop, everything flat by 15:00.
- Daily guards: `max_trades`, and stop for the day at -daily_loss_pct of capital. The kill
  switch is honoured.
PAPER ONLY: fills are simulated at the live bid/ask (or LTP +/- spread). No orders are sent.
"""
# REUSE-CHECKED: fast options|option scalper across repo -> options/sim.py has the model
# backtest; this is the live paper trader (separate from the futures Engine because the
# signal instrument (index) differs from the traded instrument (option))

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any

from kitequant.core.types import Bar, Segment, Side
from kitequant.costs import CostModel


@dataclass(frozen=True)
class FastConfig:
    capital: float = 10_000.0
    risk_pct: float = 0.10
    tp: float = 0.05
    sl: float = 0.10
    max_hold_min: int = 20
    max_trades: int = 3
    daily_loss_pct: float = 0.20
    entry_start: time = time(9, 30)
    entry_end: time = time(14, 30)
    flat_at: time = time(15, 0)
    spread_pts: float = 0.5
    max_otm_steps: int = 4
    min_premium: float = 20.0  # never buy lottery-ticket strikes
    step: float = 50.0


@dataclass
class Quote:
    ltp: float
    bid: float | None
    ask: float | None
    ts: datetime


@dataclass
class OpenPos:
    symbol: str
    call: bool
    strike: float
    qty: int
    entry: float
    stop: float
    target: float
    opened: datetime
    entry_cost: float


@dataclass
class FastTrade:
    symbol: str
    side: str
    strike: float
    qty: int
    entry: float
    exit: float
    opened: str
    closed: str
    reason: str
    charges: float
    net: float


@dataclass
class FastOptionsTrader:
    cfg: FastConfig
    costs: CostModel
    lot: int
    option_symbol: Callable[[float, bool], str | None]  # (strike, call) -> tradingsymbol
    log_dir: Path = Path("runs") / "fast"
    kill_switch: Callable[[], bool] = lambda: False
    quotes: dict[str, Quote] = field(default_factory=dict)
    trades: list[FastTrade] = field(default_factory=list)
    events: list[str] = field(default_factory=list)
    pos: OpenPos | None = None
    or_hi: float = float("-inf")
    or_lo: float = float("inf")
    halted: bool = False
    last_index: float = 0.0

    # ----------------------------------------------------------- bookkeeping
    @property
    def day_net(self) -> float:
        return round(sum(t.net for t in self.trades), 2)

    def _note(self, now: datetime, msg: str) -> None:
        line = f"{now:%H:%M:%S} {msg}"
        self.events.append(line)
        print(line, flush=True)

    def _leg(self, side: Side, px: float, now: datetime) -> float:
        return self.costs.leg(Segment.OPT, side, self.lot, max(px, 0.05), now.date()).total

    def _buy_px(self, q: Quote) -> float:
        return q.ask if q.ask else q.ltp + self.cfg.spread_pts

    def _sell_px(self, q: Quote) -> float:
        return q.bid if q.bid else max(0.05, q.ltp - self.cfg.spread_pts)

    # ---------------------------------------------------------------- inputs
    def on_option_quote(
        self, symbol: str, ltp: float, bid: float | None, ask: float | None, now: datetime
    ) -> None:
        self.quotes[symbol] = Quote(ltp, bid, ask, now)
        if self.pos is not None and self.pos.symbol == symbol:
            self._manage(now)

    def on_index_bar(self, bar: Bar) -> None:
        """Completed 1-minute NIFTY index bar."""
        now = bar.end
        self.last_index = bar.close
        if bar.ts.time() < self.cfg.entry_start:
            self.or_hi = max(self.or_hi, bar.high)
            self.or_lo = min(self.or_lo, bar.low)
            return
        self.on_time(now)
        if (
            self.pos is not None
            or self.halted
            or len(self.trades) >= self.cfg.max_trades
            or not (self.cfg.entry_start <= now.time() <= self.cfg.entry_end)
            or now.minute % 5 != 0
            or self.or_hi == float("-inf")
        ):
            return
        if self.kill_switch():
            return
        if bar.close > self.or_hi:
            self._enter(True, bar.close, now)
            self.or_hi = max(self.or_hi, bar.high)
        elif bar.close < self.or_lo:
            self._enter(False, bar.close, now)
            self.or_lo = min(self.or_lo, bar.low)

    def on_time(self, now: datetime) -> None:
        if self.kill_switch() and self.pos is not None:
            self._close(now, "KILL")
            self.halted = True
        if self.pos is not None:
            self._manage(now)

    # ----------------------------------------------------------------- logic
    def _enter(self, call: bool, spot: float, now: datetime) -> None:
        atm = round(spot / self.cfg.step) * self.cfg.step
        direction = 1 if call else -1
        for n in range(self.cfg.max_otm_steps + 1):
            strike = atm + direction * n * self.cfg.step
            sym = self.option_symbol(strike, call)
            q = self.quotes.get(sym) if sym else None
            if sym is None or q is None or q.ltp <= 0:
                continue
            if (now - q.ts).total_seconds() > 120:
                continue  # stale quote
            px = self._buy_px(q)
            if px * self.lot > self.cfg.capital * 0.95 or px < self.cfg.min_premium:
                continue
            max_loss = self.cfg.capital * self.cfg.risk_pct
            sl = min(self.cfg.sl, max_loss / (px * self.lot))
            cost = self._leg(Side.BUY, px, now)
            # A TARGET exit must be a real win after both legs' charges and the spread.
            breakeven = px + (2 * cost) / self.lot + 2 * self.cfg.spread_pts
            target = max(px * (1 + self.cfg.tp), breakeven)
            self.pos = OpenPos(sym, call, strike, self.lot, px, px * (1 - sl), target, now, cost)
            self._note(
                now,
                f"BUY {sym} @ {px:.2f} x{self.lot} (Rs {px * self.lot:,.0f}) "
                f"target {target:.2f} stop {px * (1 - sl):.2f} "
                f"| NIFTY {spot:,.1f} broke range "
                f"{self.or_lo:,.1f}-{self.or_hi:,.1f}",
            )
            return
        self._note(
            now,
            f"signal {'CE' if call else 'PE'} skipped: no affordable fresh quote "
            f"within {self.cfg.max_otm_steps} strikes for Rs {self.cfg.capital:,.0f}",
        )

    def _manage(self, now: datetime) -> None:
        p = self.pos
        if p is None:
            return
        q = self.quotes.get(p.symbol)
        if q is not None:
            bid = self._sell_px(q)
            if bid <= p.stop:
                self._close(now, "STOP")
                return
            if bid >= p.target:
                self._close(now, "TARGET")
                return
        if now - p.opened >= timedelta(minutes=self.cfg.max_hold_min):
            self._close(now, "TIME")
        elif now.time() >= self.cfg.flat_at:
            self._close(now, "FLAT")

    def _close(self, now: datetime, reason: str) -> None:
        p = self.pos
        if p is None:
            return
        q = self.quotes.get(p.symbol)
        px = self._sell_px(q) if q else p.entry * 0.5  # no quote: assume a bad fill
        charges = p.entry_cost + self._leg(Side.SELL, px, now)
        net = round((px - p.entry) * p.qty - charges, 2)
        self.trades.append(
            FastTrade(
                p.symbol,
                "CE" if p.call else "PE",
                p.strike,
                p.qty,
                round(p.entry, 2),
                round(px, 2),
                p.opened.isoformat(),
                now.isoformat(),
                reason,
                round(charges, 2),
                net,
            )
        )
        self.pos = None
        self._note(
            now,
            f"EXIT {p.symbol} @ {px:.2f} ({reason}) net Rs {net:,.0f} | day Rs "
            f"{self.day_net:,.0f} | trades {len(self.trades)}",
        )
        if self.day_net <= -self.cfg.capital * self.cfg.daily_loss_pct:
            self.halted = True
            self._note(now, f"DAILY LOSS LIMIT hit (Rs {self.day_net:,.0f}): no more trades today")

    # ----------------------------------------------------------------- output
    def status(self, now: datetime) -> dict[str, object]:
        wins = sum(1 for t in self.trades if t.net > 0)
        return {
            "ts": now.isoformat(),
            "mode": "PAPER",
            "capital": self.cfg.capital,
            "equity": round(self.cfg.capital + self.day_net, 2),
            "day_net": self.day_net,
            "trades": len(self.trades),
            "wins": wins,
            "win_rate": round(wins / len(self.trades), 3) if self.trades else None,
            "halted": self.halted,
            "nifty": self.last_index,
            "opening_range": [self.or_lo, self.or_hi],
            "open_position": asdict(self.pos) if self.pos else None,
            "trade_log": [asdict(t) for t in self.trades],
            "events": self.events[-30:],
        }

    def write_status(self, now: datetime) -> None:
        self.log_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.log_dir / "status.json.tmp"
        tmp.write_text(json.dumps(self.status(now), indent=2, default=str), "utf-8")
        try:
            tmp.replace(self.log_dir / "status.json")
        except PermissionError:
            pass  # Windows: a reader (dashboard) holds the file; next write in ~2 s wins
        # 25 Nov: persist closed trades as they happen (a hard kill used to lose the day's
        # trades, which were only written in run_live's `finally`).
        n = len(self.trades)
        if n and n != getattr(self, "_saved_n", -1):
            out = self.log_dir / f"trades-{now.date()}.jsonl"
            tmp2 = out.with_suffix(".tmp")
            tmp2.write_text("".join(json.dumps(asdict(tr)) + "\n" for tr in self.trades), "utf-8")
            try:
                tmp2.replace(out)
                self._saved_n = n
            except PermissionError:
                pass


def run_live(
    cfg: FastConfig,
    costs: CostModel,
    strikes_each_side: int = 10,
    until: time = time(15, 5),
    smart: bool = False,
    poll_every_s: float = 90.0,
) -> FastOptionsTrader:
    """Stream NIFTY index + a strip of nearest-expiry options from Kite; trade on PAPER."""
    from kitequant.brokers.kite import KiteInstrument, client, resolve
    from kitequant.core.timeutil import now_ist
    from kitequant.safety import is_killed

    kite = client()
    today = now_ist().date()
    idx = resolve(kite, "NIFTY-FUT", index_proxy=True)
    rows = [
        r
        for r in kite.instruments("NFO")
        if r["name"] == "NIFTY" and r["instrument_type"] in ("CE", "PE") and r["expiry"] >= today
    ]
    expiry = min(r["expiry"] for r in rows)
    rows = [r for r in rows if r["expiry"] == expiry]
    lot = int(rows[0]["lot_size"])
    ref = float(kite.ltp(["NSE:NIFTY 50"])["NSE:NIFTY 50"]["last_price"])
    atm = round(ref / cfg.step) * cfg.step
    lo_k, hi_k = atm - strikes_each_side * cfg.step, atm + strikes_each_side * cfg.step
    strip = [r for r in rows if lo_k <= float(r["strike"]) <= hi_k]
    sym_map = {
        (float(r["strike"]), r["instrument_type"] == "CE"): r["tradingsymbol"] for r in strip
    }
    opts = [
        KiteInstrument(
            r["tradingsymbol"],
            int(r["instrument_token"]),
            r["tradingsymbol"],
            "NFO",
            lot,
            float(r["tick_size"]),
            expiry,
        )
        for r in strip
    ]
    trader: FastOptionsTrader
    if smart:
        from kitequant.smartopt import SmartOptionsTrader, default_log_dir

        trader = SmartOptionsTrader(
            cfg,
            costs,
            lot,
            lambda k, c: sym_map.get((k, c)),
            log_dir=default_log_dir(),
            kill_switch=is_killed,
            expiry=expiry,
        )
        n = trader.bootstrap(kite, idx.token, now_ist())
        trader.poll(kite, sym_map, now_ist())
        print(
            f"SMART mode: warmed up on {n} of today's 1-minute bars; chain {trader.chain}; "
            f"VIX {trader.vix}"
        )
    else:
        trader = FastOptionsTrader(
            cfg, costs, lot, lambda k, c: sym_map.get((k, c)), kill_switch=is_killed
        )
    restore_today(trader, now_ist())  # restarted mid-day: keep today's trades for limits/P&L
    if not smart and now_ist().time() > cfg.entry_start:  # started late: rebuild the range
        start = now_ist().replace(hour=9, minute=15, second=0, microsecond=0)
        hist = kite.historical_data(idx.token, start, now_ist(), "minute")
        for r in hist:
            ts = r["date"]
            if ts.time() < cfg.entry_start:
                trader.or_hi = max(trader.or_hi, float(r["high"]))
                trader.or_lo = min(trader.or_lo, float(r["low"]))
        last = max((datetime.fromisoformat(t.closed) for t in trader.trades), default=None)
        for r in hist:  # past breakouts already extended the range edge they traded
            ts = r["date"]
            if last is not None and cfg.entry_start <= ts.time() and ts <= last:
                if any(t.side == "PE" for t in trader.trades):
                    trader.or_lo = min(trader.or_lo, float(r["low"]))
                if any(t.side == "CE" for t in trader.trades):
                    trader.or_hi = max(trader.or_hi, float(r["high"]))
        print(f"opening range rebuilt from history: {trader.or_lo:,.1f}-{trader.or_hi:,.1f}")
    print(
        f"PAPER fast-options: capital Rs {cfg.capital:,.0f}, risk/trade "
        f"{cfg.risk_pct:.0%} (Rs {cfg.capital * cfg.risk_pct:,.0f}), target +{cfg.tp:.0%}, "
        f"stop -{cfg.sl:.0%}, max {cfg.max_trades} trades, expiry {expiry}"
        f"{' (EXPIRY DAY - extreme risk)' if expiry == today else ''}, "
        f"{len(opts)} option contracts streamed around ATM {atm:,.0f}"
    )
    extra = []
    if smart:
        from kitequant.smartopt import BANK_SYMBOL, BANK_TOKEN

        extra = [KiteInstrument(BANK_SYMBOL, BANK_TOKEN, "NIFTY BANK", "NSE", 1, 0.05, None)]
    stream_loop(kite, [trader], idx.symbol, [idx, *opts, *extra], sym_map, until, poll_every_s)
    return trader


def restore_today(trader: FastOptionsTrader, now: datetime) -> None:
    """Reload today's closed trades (restart mid-day) so limits, P&L and locks carry over."""
    prior = trader.log_dir / f"trades-{now.date()}.jsonl"
    if not prior.exists():
        return
    trader.trades = [
        FastTrade(**json.loads(line)) for line in prior.read_text("utf-8").splitlines() if line
    ]
    if trader.trades:
        print(
            f"[{trader.log_dir.name}] restored {len(trader.trades)} trade(s), day Rs "
            f"{trader.day_net:,.0f}"
        )
        restore = getattr(trader, "restore_state", None)
        if restore is not None:
            restore(now)


def stream_loop(
    kite: Any,
    traders: list[FastOptionsTrader],
    index_symbol: str,
    instruments: list[Any],
    sym_map: dict[tuple[float, bool], str],
    until: time,
    poll_every_s: float = 90.0,
) -> None:
    """One Kite websocket feeding one or many paper traders (brain lab) the same ticks."""
    from kitequant.brokers.kite import KiteTickStream
    from kitequant.core.timeutil import at, now_ist
    from kitequant.data.bars import TickBarBuilder

    today = now_ist().date()
    stream = KiteTickStream(instruments)
    stream.start()
    builder = TickBarBuilder(1)
    stop_at = at(today, until)
    last_status = now_ist() - timedelta(seconds=10)
    last_poll = now_ist()
    pollers = [t for t in traders if hasattr(t, "poll")]
    # 1 Dec watchdog: no index tick for stall_s in market hours -> rebuild the socket
    # (retried every stall_s until ticks return). Positions stay open and managed.
    stall_s = 90.0
    last_restart = now_ist()
    try:
        for item in stream:
            now = now_ist()
            seen = max(stream.last_tick_at or last_restart, last_restart)
            silent = (now - seen).total_seconds()
            if silent > stall_s and time(9, 15) <= now.time() < time(15, 30):
                msg = f"{now:%H:%M:%S} no ticks for {silent:.0f}s -> reconnect"
                print(f"[watchdog] {msg}", flush=True)
                stream.restart()
                last_restart = now
            if pollers and (now - last_poll).total_seconds() >= poll_every_s:
                pollers[0].poll(kite, sym_map, now)  # one API call, shared result
                for t in pollers[1:]:
                    t.chain, t.vix, t.vix_open = (  # type: ignore[attr-defined]
                        pollers[0].chain,  # type: ignore[attr-defined]
                        pollers[0].vix,  # type: ignore[attr-defined]
                        pollers[0].vix_open,  # type: ignore[attr-defined]
                    )
                    if pollers[0].oi_hist:  # type: ignore[attr-defined]
                        t.oi_hist.append(pollers[0].oi_hist[-1])  # type: ignore[attr-defined]
                last_poll = now
            if item is None:
                bars = builder.flush(now - timedelta(seconds=2))
                for t in traders:
                    for b in bars:
                        t.on_index_bar(b)
                    t.on_time(now)
            elif item.symbol.startswith("FUT:"):
                for t in traders:
                    if hasattr(t, "on_future_tick"):
                        t.on_future_tick(item.ltp, item.oi, item.volume)
            elif item.symbol.startswith("EQ:"):
                for t in traders:
                    if hasattr(t, "on_stock_tick"):
                        t.on_stock_tick(item.symbol[3:], item.ltp)
            elif item.symbol.startswith("BANKNIFTY"):
                for t in traders:
                    if hasattr(t, "on_bank_tick"):
                        t.on_bank_tick(item.ltp)
            elif item.symbol == index_symbol:
                done = builder.update(item)
                for t in traders:
                    if hasattr(t, "on_index_tick"):
                        t.on_index_tick(item.ltp, now)
                    if done is not None:
                        t.on_index_bar(done)
            else:
                for t in traders:
                    t.on_option_quote(item.symbol, item.ltp, item.bid, item.ask, now)
            if (now - last_status).total_seconds() >= 2:
                for t in traders:
                    t.write_status(now)
                last_status = now
            if now >= stop_at:
                break
    except KeyboardInterrupt:
        print("stopped by user")
    finally:
        stream.stop()
        for t in traders:
            t._close(now_ist(), "END")
            t.write_status(now_ist())
            out = t.log_dir / f"trades-{today}.jsonl"
            with out.open("w", encoding="utf-8") as fh:  # full day (restored + new)
                for tr in t.trades:
                    fh.write(json.dumps(asdict(tr)) + "\n")
