# 23. Streaming brain (v2): design contract

Started 25 Nov 2026 on the user's order: a continuous, multi-timescale brain that is AI/ML-based and rule-based at once.
This file is the **shared contract** for the parallel build. Each module has one owner, and modules talk only through the interfaces below.

## Ground rules (all builders)
- **New code location:** everything goes in `src/kitequant/stream/`. Tests go in `tests/test_stream_*.py`.
- **Files you must not edit:** `smartopt.py`, `lab.py`, `fastopt.py`, `recorder.py`, `apps/dashboard.py`, `runs/lab/*`. The live paper session is running on them.
- **Processes you must not touch:** never stop or start `kq` processes.
- **Environment:** use `uv run --no-sync`. Never run `uv add` or `uv sync`; `kq.exe` is locked. The available libraries are numpy, pandas, lightgbm, pyarrow and scipy. Do not add new dependencies (no `river`, no `polars`).
- **Safety:** PAPER only. Nothing in this package may call `kite.place_order`.
- **Money:**
  - Charges come from `kitequant.costs.CostModel`.
  - The lot is 65.
  - User rules: hard loss cap of 2.5% per day, an aim of 5% then a profit lock (from `SmartConfig.day_aim_pct` and related settings).
  - **No single trade may have a worst case bigger than the remaining day cap.**

## Data available
| Source | Path | Resolution / span |
|---|---|---|
| Recorded ticks | `data/raw/<date>/ticks-*.jsonl.gz` (+ `instruments-*.json` mapping token→symbol/kind) | ~1 tick/s per instrument, 5-level depth, OI; only ~1.5 h so far (23 & 25 Nov). Compact schema `k,t,p,v,oi,bq,sq,atp,lq,o,d` + `r` (receive epoch s, from 25 Nov 13:05). gz may lack an end marker: read with zlib streaming and tolerate truncation. |
| Kite minute | `data/lake/kite/minute/` | 1-min OHLCV NIFTY/BANKNIFTY/stocks 2015+ |
| Futures continuous | `data/lake/kite/futcont/` | 1-min futures with OI |
| Options minute | `data/lake/kite/options/` | 1-min for recently live contracts only |
| Daily / EOD | `data/lake/kite/daily`, `data/lake/nse` (bhavcopy, participant OI), `data/lake/derived` | daily 2015+ |

## Interfaces
```python
# stream/ticks.py          (owner: CORE)
@dataclass(slots=True)
class Tick: token:int; ts:float  # epoch seconds (exchange time; r if finer)
    ltp:float; vol:float|None; oi:float|None; bq:float|None; sq:float|None
    bids:np.ndarray|None; asks:np.ndarray|None   # shape (5,2) price,qty
class TickSource(Protocol):
    def __iter__(self) -> Iterator[list[Tick]]: ...   # batches, time-ordered
ReplaySource(day: date, root=Path("data/raw"))      # recorded files
MinuteReplaySource(start: date, end: date)          # synthesises 1 tick/min from the lake (years of history)
# stream/book.py           (owner: CORE)
class Universe: tokens, kind (index/fut/opt/eq/vix), strike, is_call, expiry, slot index
class SecondBook: on_ticks(list[Tick]); roll(ts) -> None  # closes a 1-s bar per slot
    state arrays: last, mid, spread, bid1, ask1, bidq1, askq1, depth_imb5, vol, oi  (n_slots,)
# stream/features.py       (owner: CORE)
HALF_LIVES = (1, 5, 15, 60, 300, 900, 3600, 86400)   # seconds
class FeatureEngine: update(book, ts) -> FeatureVector   # O(1) per second, vectorised
FeatureVector: names: list[str]; x: np.ndarray (float32); ts: float
# stream/model.py          (owner: LEARN)
class OnlineModel: predict(x)->dict[horizon,(p_up,p_down)]; learn(x, horizon, label)
HORIZONS = (30, 120, 300, 900)  # seconds
class PriorModel: LightGBM trained offline on multi-timescale MINUTE features (years); score(x)->float
# stream/memory.py         (owner: LEARN)
class DecisionMemory: record(decision); resolve(ts, prices); features() -> np.ndarray
# stream/regime.py         (owner: LEARN)
class Regime: update(fv) -> int  (0 calm, 1 normal, 2 wild)
# stream/policy.py, risk.py, fills.py, engine.py, replay.py, live.py  (owner: RUN)
class Engine: on_ticks(batch); on_second(ts) -> Decision|None
  pipeline per second: book -> features -> regime -> prior+online model -> RULE gates -> policy
  (expected edge after cost) -> risk (caps, worst-case <= remaining cap) -> paper executor
CLI: kq stream (live paper, own websocket), kq stream-replay --day D | --minute-from A --minute-to B,
     kq stream-bench
```

## Acceptance gates
- **Correctness:** the engine never looks ahead. Mutating ticks after time t must not change any decision at t.
- **Speed:** p99 ≤ 10 ms per second of decision work.
- **Determinism:** replay gives identical output on repeated runs.
- **Honest fills:** a random policy must lose about spread + costs per trade.
- **The bar for the strategy:** beat random entries and the current `balanced` brain on held-out data before it "counts".
