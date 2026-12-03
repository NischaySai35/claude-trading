"""Zerodha Kite Connect adapter: daily manual login, instruments, historical data, live ticks.

SCOPE (deliberate): this module has NO order-placement code. Paper trading only needs data.
Live order routing is added in Phase 6 behind the promotion gates, the static-IP VPS and the
watchdog, per docs/03 decisions 5 and 9.

Requires the optional dependency:  uv sync --extra kite
Credentials come from environment variables or a local .env file (gitignored):
    KITE_API_KEY=...      KITE_API_SECRET=...
"""
# REUSE-CHECKED: kiteconnect|KiteTicker|login across repo -> no existing code (new repo)

from __future__ import annotations

import contextlib
import json
import os
import queue
import threading
import time as _time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from kitequant.core.timeutil import IST, at, now_ist, to_ist
from kitequant.core.types import Bar, Tick

SESSION_FILE = Path.home() / ".kitequant" / "session.json"
INDEX_PROXIES = {"NIFTY-FUT": "NIFTY 50", "BANKNIFTY-FUT": "NIFTY BANK", "INDIA-VIX": "INDIA VIX"}
# Kite historical: max days per request by interval (docs/04 §1, VERIFY)
MAX_DAYS = {
    "minute": 60,
    "3minute": 100,
    "5minute": 100,
    "10minute": 100,
    "15minute": 200,
    "30minute": 200,
    "60minute": 400,
    "day": 2000,
}


class KiteUnavailable(RuntimeError):
    pass


def _kiteconnect() -> Any:
    try:
        import kiteconnect
    except ImportError as exc:  # pragma: no cover - depends on optional extra
        raise KiteUnavailable("kiteconnect is not installed. Run:  uv sync --extra kite") from exc
    return kiteconnect


def load_dotenv(path: Path = Path(".env")) -> None:
    """Minimal .env reader (KEY=VALUE lines). Never overrides real environment variables."""
    if not path.exists():
        return
    for line in path.read_text("utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def credentials() -> tuple[str, str]:
    load_dotenv()
    key, secret = os.environ.get("KITE_API_KEY"), os.environ.get("KITE_API_SECRET")
    if not key or not secret:
        raise KiteUnavailable(
            "Set KITE_API_KEY and KITE_API_SECRET (environment or .env). See .env.example."
        )
    return key, secret


# ---------------------------------------------------------------- session/token
def _last_6am(now: datetime) -> datetime:
    six = at(now.date(), time(6, 0))
    return six if now >= six else six - timedelta(days=1)


def token_is_fresh(login_time: datetime, now: datetime | None = None) -> bool:
    """Kite access tokens expire at 06:00 IST the next day."""
    now = now or now_ist()
    return to_ist(login_time) >= _last_6am(now)


def save_session(api_key: str, access_token: str, path: Path = SESSION_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {"api_key": api_key, "access_token": access_token, "login_time": now_ist().isoformat()}
        ),
        "utf-8",
    )
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)


def load_access_token(api_key: str, path: Path = SESSION_FILE) -> str | None:
    if not path.exists():
        return None
    data = json.loads(path.read_text("utf-8"))
    if data.get("api_key") != api_key:
        return None
    if not token_is_fresh(datetime.fromisoformat(data["login_time"])):
        return None
    return str(data["access_token"])


def parse_request_token(text: str) -> str:
    text = text.strip()
    if text.startswith("http"):
        qs = parse_qs(urlparse(text).query)
        if qs.get("status", ["success"])[0] != "success":
            raise ValueError("login was not successful according to the redirect URL")
        tokens = qs.get("request_token")
        if not tokens:
            raise ValueError("no request_token in URL")
        return tokens[0]
    return text


def login_url() -> str:
    kc = _kiteconnect()
    api_key, _ = credentials()
    return str(kc.KiteConnect(api_key=api_key).login_url())


def interactive_login(redirect: str | None = None) -> str:
    """Manual daily login (Zerodha does not endorse automating 2FA). Returns access token.
    `redirect`: the redirect URL / request_token if already obtained (non-interactive)."""
    import webbrowser

    kc = _kiteconnect()
    api_key, api_secret = credentials()
    kite = kc.KiteConnect(api_key=api_key)
    if redirect is None:
        url = kite.login_url()
        print(f"\n1) Log in to Kite in your browser:\n   {url}\n")
        with contextlib.suppress(Exception):
            webbrowser.open(url)
        redirect = input("2) Paste the FULL redirect URL (or just the request_token): ")
    request_token = parse_request_token(redirect)
    data = kite.generate_session(request_token, api_secret=api_secret)
    token = str(data["access_token"])
    save_session(api_key, token)
    uid = str(data.get("user_id", "?"))
    print(f"Logged in (user ...{uid[-3:]}). Token valid until 06:00 IST tomorrow.")
    return token


def client() -> Any:
    kc = _kiteconnect()
    api_key, _ = credentials()
    token = load_access_token(api_key)
    if token is None:
        raise KiteUnavailable("No valid Kite session for today. Run:  kq login")
    kite = kc.KiteConnect(api_key=api_key)
    kite.set_access_token(token)
    return kite


# --------------------------------------------------------------------- instruments
@dataclass(frozen=True, slots=True)
class KiteInstrument:
    symbol: str  # our symbol, e.g. NIFTY-FUT
    token: int
    tradingsymbol: str
    exchange: str
    lot_size: int
    tick_size: float
    expiry: date | None


def pick_future(
    rows: list[dict[str, Any]], underlying: str, today: date, roll_days: int = 3
) -> dict[str, Any]:
    """Nearest future whose expiry is more than `roll_days` calendar days away.
    Avoids trading a contract in its final days (expiry-day liquidity, extra margin)."""
    futs = [
        r
        for r in rows
        if r["name"] == underlying and r["instrument_type"] == "FUT" and r["expiry"] >= today
    ]
    if not futs:
        raise ValueError(f"no live futures for {underlying}")
    eligible = [r for r in futs if (r["expiry"] - today).days > roll_days]
    return min(eligible or futs, key=lambda x: x["expiry"])


def resolve(
    kite: Any,
    symbol: str,
    today: date | None = None,
    index_proxy: bool = False,
    roll_days: int = 3,
) -> KiteInstrument:
    """Map our symbol to a Kite instrument. `-FUT` -> nearest future not within `roll_days`
    of expiry; index_proxy=True -> the underlying index (longer history, no volume)."""
    today = today or now_ist().date()
    if index_proxy:
        name = INDEX_PROXIES.get(symbol)
        if name is None:
            raise ValueError(f"no index proxy for {symbol}")
        for row in kite.instruments("NSE"):
            if row["tradingsymbol"] == name:
                return KiteInstrument(
                    symbol,
                    int(row["instrument_token"]),
                    name,
                    "NSE",
                    1,
                    float(row["tick_size"] or 0.05),
                    None,
                )
        raise ValueError(f"index {name} not found")
    if symbol.endswith("-FUT"):
        underlying = symbol[: -len("-FUT")]
        r = pick_future(kite.instruments("NFO"), underlying, today, roll_days)
        return KiteInstrument(
            symbol,
            int(r["instrument_token"]),
            r["tradingsymbol"],
            "NFO",
            int(r["lot_size"]),
            float(r["tick_size"]),
            r["expiry"],
        )
    for row in kite.instruments("NSE"):
        if row["tradingsymbol"] == symbol:
            return KiteInstrument(
                symbol,
                int(row["instrument_token"]),
                symbol,
                "NSE",
                int(row["lot_size"] or 1),
                float(row["tick_size"]),
                None,
            )
    raise ValueError(f"instrument {symbol} not found on NSE")


# ------------------------------------------------------------------- historical
def _stamp(ts: datetime, interval: str) -> datetime:
    """Kite day candles are stamped 00:00; move them to the 09:15 session open."""
    if interval == "day" and ts.hour == 0 and ts.minute == 0:
        return ts.replace(hour=9, minute=15)
    return ts


def fetch_history(
    kite: Any,
    inst: KiteInstrument,
    start: date,
    end: date,
    interval: str = "minute",
    pause_s: float = 0.4,
) -> list[Bar]:
    """Chunked, rate-limited (<3 req/s) historical download."""
    step = MAX_DAYS.get(interval, 60)
    minutes = {"minute": 1, "day": 375}.get(interval) or int(interval.replace("minute", ""))
    out: list[Bar] = []
    cur = start
    while cur <= end:
        chunk_end = min(end, cur + timedelta(days=step - 1))
        rows = kite.historical_data(inst.token, cur, chunk_end, interval)
        for r in rows:
            out.append(
                Bar(
                    inst.symbol,
                    _stamp(to_ist(r["date"]), interval),
                    minutes,
                    float(r["open"]),
                    float(r["high"]),
                    float(r["low"]),
                    float(r["close"]),
                    float(r.get("volume", 0) or 0),
                )
            )
        cur = chunk_end + timedelta(days=1)
        _time.sleep(pause_s)
    out.sort(key=lambda b: b.ts)
    return out


# --------------------------------------------------------------------- live ticks
class KiteTickStream:
    """Wraps KiteTicker (runs in its own thread) and exposes a blocking iterator of
    Tick objects, with `None` heartbeats every second so the caller can flush bars and run
    safety checks even when no ticks arrive."""

    def __init__(self, instruments: list[KiteInstrument]) -> None:
        api_key, _ = credentials()
        token = load_access_token(api_key)
        if token is None:
            raise KiteUnavailable("No valid Kite session for today. Run:  kq login")
        self._by_token = {i.token: i.symbol for i in instruments}
        self._q: queue.Queue[Tick] = queue.Queue(maxsize=100_000)
        self.last_tick_at: datetime | None = None
        self.connected = threading.Event()
        self._api_key, self._token = api_key, token
        self._ws = self._make_ws()

    def _make_ws(self) -> Any:
        ws = _kiteconnect().KiteTicker(self._api_key, self._token)
        ws.on_ticks = self._on_ticks
        ws.on_connect = self._on_connect
        ws.on_close = lambda ws, code, reason: self.connected.clear()
        ws.on_error = lambda ws, code, reason: print(f"[ticker] error {code}: {reason}", flush=True)
        ws.on_reconnect = lambda ws, n: print(f"[ticker] reconnecting (attempt {n})", flush=True)
        return ws

    def restart(self) -> None:
        """Drop the socket and open a fresh one; queued ticks and caller state are kept.
        1 Dec: after a DNS outage KiteTicker stopped reconnecting silently, and the minute
        brain sat blind from 11:32 to close."""
        with contextlib.suppress(Exception):
            self._ws.close()
        self.connected.clear()
        self._ws = self._make_ws()
        self._ws.connect(threaded=True)

    def _on_connect(self, ws: Any, response: Any) -> None:
        tokens = list(self._by_token)
        ws.subscribe(tokens)
        ws.set_mode(ws.MODE_FULL, tokens)
        self.connected.set()
        print(f"[ticker] connected, subscribed {len(tokens)} instruments")

    def _on_ticks(self, ws: Any, ticks: list[dict[str, Any]]) -> None:
        for raw in ticks:
            sym = self._by_token.get(int(raw["instrument_token"]))
            if sym is None:
                continue
            ts = raw.get("exchange_timestamp") or raw.get("last_trade_time")
            ts = to_ist(ts) if isinstance(ts, datetime) else now_ist()
            depth = raw.get("depth") or {}
            buys, sells = depth.get("buy") or [], depth.get("sell") or []
            tick = Tick(
                sym,
                ts,
                float(raw["last_price"]),
                float(raw.get("volume_traded", raw.get("volume", 0)) or 0),
                float(buys[0]["price"]) if buys and buys[0]["price"] else None,
                float(sells[0]["price"]) if sells and sells[0]["price"] else None,
                float(raw["oi"]) if raw.get("oi") else None,
                float(raw["total_buy_quantity"]) if raw.get("total_buy_quantity") else None,
                float(raw["total_sell_quantity"]) if raw.get("total_sell_quantity") else None,
            )
            self.last_tick_at = now_ist()
            try:
                self._q.put_nowait(tick)
            except queue.Full:
                print("[ticker] queue full - dropping tick (consumer too slow)")

    def start(self) -> None:
        self._ws.connect(threaded=True)

    def stop(self) -> None:
        with contextlib.suppress(Exception):
            self._ws.close()

    def __iter__(self) -> Iterator[Tick | None]:
        while True:
            try:
                yield self._q.get(timeout=1.0)
            except queue.Empty:
                yield None


def market_is_open(now: datetime | None = None) -> bool:
    now = now or now_ist()
    return now.weekday() < 5 and time(9, 15) <= now.astimezone(IST).time() < time(15, 30)
