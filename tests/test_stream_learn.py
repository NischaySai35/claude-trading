"""Tests for the LEARN side of the streaming brain: online FTRL model, prior features,
decision memory and the regime classifier (docs/23)."""
# REUSE-CHECKED: ftrl|DecisionMemory|test_stream|regime hysteresis in tests/ -> none; new
# modules in src/kitequant/stream/ need their own tests.

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from kitequant.stream.memory import DecisionMemory
from kitequant.stream.model import OnlineModel
from kitequant.stream.prior import features_from_minutes, make_labels
from kitequant.stream.regime import CALM, NORMAL, WILD, Regime


def _auc(score: np.ndarray, y: np.ndarray) -> float:
    from scipy.stats import rankdata

    r = rankdata(score)
    n1 = y.sum()
    n0 = len(y) - n1
    return float((r[y == 1].sum() - n1 * (n1 + 1) / 2) / (n1 * n0))


# ----------------------------------------------------------------------------- online model
def _synthetic(n: int, d: int, signal: bool, seed: int) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    X = rng.normal(size=(n, d)) * rng.uniform(0.5, 20, size=d) + rng.normal(size=d) * 5
    if signal:
        z = (X[:, 0] - X[:, 0].mean()) / X[:, 0].std() - (X[:, 1] - X[:, 1].mean()) / X[:, 1].std()
        move = 3.0 * z + rng.normal(scale=3.0, size=n)
    else:
        move = rng.normal(scale=6.0, size=n)
    lab = np.where(move > 4, 1, np.where(move < -4, -1, 0))
    return X, lab


@pytest.mark.parametrize("signal", [True, False])
def test_ftrl_learns_signal_not_noise(signal: bool) -> None:
    d = 12
    X, lab = _synthetic(8000, d, signal, seed=1 if signal else 2)
    m = OnlineModel([f"f{i}" for i in range(d)], horizons=(30,))
    for i in range(6000):
        m.scaler.update(X[i])
        m.learn(X[i], 30, int(lab[i]))
    test = slice(6000, 8000)
    p = np.array([m.predict(x)[30] for x in X[test]])
    auc_up = _auc(p[:, 0], (lab[test] == 1).astype(int))
    auc_dn = _auc(p[:, 1], (lab[test] == -1).astype(int))
    if signal:
        assert auc_up > 0.7 and auc_dn > 0.7
    else:
        assert abs(auc_up - 0.5) < 0.05 and abs(auc_dn - 0.5) < 0.05


def test_ftrl_weight_cap() -> None:
    m = OnlineModel(["a", "b"], horizons=(30,), max_dw=0.01, alpha=10.0, l1=0.0)
    w0 = m.w.copy()
    m.scaler.update(np.array([0.0, 0.0]))
    m.scaler.update(np.array([1.0, 1.0]))
    m.learn(np.array([5.0, -5.0]), 30, 1)
    assert np.abs(m.w - w0).max() <= 0.01 + 1e-12


def test_delayed_labels_use_price_at_resolution_only() -> None:
    m = OnlineModel(["a"], horizons=(30,), cost_pts=4.0)
    m.observe(0.0, np.array([1.0]), price=100.0)
    assert m.resolve(10.0, 500.0) == 0  # horizon not elapsed: never labelled with this price
    assert m.pending() == {30: 1}
    assert m.resolve(30.0, 95.0) == 1  # labelled with the price seen at t+30: down
    assert m.loss[30].pos.tolist() == [1.0, 2.0]  # Laplace prior + one 'down'
    assert m.pending() == {30: 0}


def test_delayed_labels_drop_stale() -> None:
    m = OnlineModel(["a"], horizons=(30,), max_lag=60.0)
    m.observe(0.0, np.array([1.0]), price=100.0)
    assert m.resolve(3600.0, 200.0) == 0  # overnight: dropped, not labelled
    assert m.dropped == 1


def test_online_state_at_t_independent_of_future_prices() -> None:
    rng = np.random.default_rng(3)
    xs = rng.normal(size=(400, 4))
    px = 100 + np.cumsum(rng.normal(size=400))
    px2 = px.copy()
    px2[250:] += rng.normal(scale=50, size=150)  # mutate the future after t=249

    def run(prices: np.ndarray, upto: int) -> tuple[np.ndarray, dict]:
        m = OnlineModel(list("abcd"), horizons=(30, 120))
        preds = {}
        for t in range(upto):
            m.resolve(float(t), prices[t])
            preds[t] = m.observe(float(t), xs[t], prices[t])
        return m.w.copy(), preds

    w1, p1 = run(px, 250)
    w2, p2 = run(px2, 250)
    assert np.array_equal(w1, w2)
    assert p1 == p2


def test_model_save_load_roundtrip(tmp_path) -> None:
    m = OnlineModel(list("abc"), horizons=(30, 120))
    rng = np.random.default_rng(0)
    for t in range(300):
        m.resolve(float(t), 100 + t * 0.2)
        m.observe(float(t), rng.normal(size=3), 100 + t * 0.2, regime=t % 3)
    path = m.save(tmp_path / "snap")
    m2 = OnlineModel.load(path)
    x = rng.normal(size=3)
    assert m.predict(x, 2) == m2.predict(x, 2)
    assert m.loss_report() == m2.loss_report()


# ----------------------------------------------------------------------------- prior features
def _minutes(days: int = 6, seed: int = 0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    idx = []
    for d in pd.bdate_range("2024-03-04", periods=days):
        idx.extend(pd.date_range(d + pd.Timedelta("09:15:00"), periods=375, freq="min"))
    idx = pd.DatetimeIndex(idx)
    c = 22000 * np.exp(np.cumsum(rng.normal(scale=4e-4, size=len(idx))))
    o = np.r_[c[0], c[:-1]]
    hi = np.maximum(o, c) * (1 + rng.uniform(0, 2e-4, len(c)))
    lo = np.minimum(o, c) * (1 - rng.uniform(0, 2e-4, len(c)))
    bank = 47000 * np.exp(np.cumsum(rng.normal(scale=5e-4, size=len(idx))))
    vix = 14 + np.cumsum(rng.normal(scale=0.01, size=len(idx)))
    return pd.DataFrame(
        {"open": o, "high": hi, "low": lo, "close": c, "bank_close": bank, "vix_close": vix},
        index=idx,
    )


def test_prior_features_are_causal() -> None:
    df = _minutes()
    fut = pd.DataFrame(
        {"close": np.linspace(22000, 22100, 8), "oi": np.linspace(1e7, 1.2e7, 8)},
        index=pd.bdate_range("2024-02-29", periods=8),
    )
    full = features_from_minutes(df, fut)
    rng = np.random.default_rng(9)
    for t in (400, 800, 1130, 1500, len(df) - 2):
        cut = df.iloc[: t + 1]
        # mutate everything after t (and daily futures dated on/after t's session)
        fut_mut = fut.copy()
        later = fut_mut.index >= df.index[t].normalize()
        fut_mut.loc[later, ["close", "oi"]] *= 1 + rng.uniform(0.1, 0.5, (later.sum(), 2))
        mutated = df.copy()
        mutated.iloc[t + 1 :] *= 1 + rng.uniform(-0.05, 0.05, mutated.iloc[t + 1 :].shape)
        a = full.iloc[t]
        b = features_from_minutes(cut, fut_mut).iloc[t]
        c = features_from_minutes(mutated, fut_mut).iloc[t]
        np.testing.assert_allclose(a.to_numpy(), b.to_numpy(), rtol=1e-5, atol=1e-6, equal_nan=True)
        np.testing.assert_allclose(a.to_numpy(), c.to_numpy(), rtol=1e-5, atol=1e-6, equal_nan=True)
    assert full["fut_oi_chg_prev"].notna().any()


def test_prior_labels_stay_within_session() -> None:
    df = _minutes(days=2)
    lab = make_labels(df, 15)
    last_bars = df.index.normalize() != pd.Series(df.index).shift(-15).dt.normalize().to_numpy()
    assert lab["label"][last_bars].isna().all()
    assert lab["label"][~last_bars].notna().all()


# ----------------------------------------------------------------------------- memory
def test_memory_markouts_and_persistence(tmp_path) -> None:
    path = tmp_path / "memory.jsonl"
    mem = DecisionMemory(path=path, horizons=(30, 120, 300, 900))
    a = mem.record(
        {"ts": 0.0, "action": "long", "size": 65, "price": 100.0, "confidence": 0.6},
        x=np.array([1.0, -2.0]),
        names=["f0", "f1"],
    )
    b = mem.record({"ts": 10.0, "action": -1, "size": 65, "price": 101.0, "confidence": 0.7})
    assert mem.resolve(20.0, 99.0) == 0
    assert mem.resolve(40.0, 103.0) == 2  # a@30 and b@30
    mem.resolve(310.0, 104.0)
    mem.close(b, 320.0, 104.0, pnl=-195.0)
    f1 = mem.feature_dict(now=400.0)
    assert mem._by_id[a].markouts[30] == pytest.approx(3.0)
    assert mem._by_id[b].markouts[30] == pytest.approx(-2.0)
    assert f1["mem_hit_rate"] == pytest.approx(0.5)
    assert f1["mem_last_dir"] == -1 and f1["mem_last_outcome"] == -1
    assert f1["mem_pnl_streak"] == -1
    assert f1["mem_secs_since_loss"] == pytest.approx(80.0)
    assert f1["mem_closed_pnl"] == pytest.approx(-195.0)
    mem2 = DecisionMemory(path=path, horizons=(30, 120, 300, 900))
    np.testing.assert_array_equal(mem.features(400.0), mem2.features(400.0))
    assert mem2._by_id[a].fsummary == {"f1": -2.0, "f0": 1.0}


def test_memory_tolerates_torn_line(tmp_path) -> None:
    path = tmp_path / "m.jsonl"
    mem = DecisionMemory(path=path)
    mem.record({"ts": 0.0, "action": 1, "size": 1, "price": 100.0, "confidence": 0.5})
    with path.open("a") as fh:
        fh.write('{"type":"decision","id":"x"')
    assert len(DecisionMemory(path=path).items) == 1


# ----------------------------------------------------------------------------- regime
def _feed(
    reg: Regime, t0: float, n: int, vol: float, rng: np.random.Generator, px0: float = 22000.0
) -> tuple[list[int], float]:
    px = px0
    out = []
    for i in range(n):
        px *= np.exp(rng.normal(scale=vol))
        out.append(reg.update(ts=t0 + i, price=px, vix=14.0))
    return out, px


@pytest.mark.parametrize("vol,expected", [(2e-4, WILD), (0.5e-5, CALM), (3e-5, NORMAL)])
def test_regime_detects_wild_and_calm(vol: float, expected: int) -> None:
    rng = np.random.default_rng(5)
    reg = Regime(hist_len=3000)
    _, px = _feed(reg, 0, 20000, 3e-5, rng)  # history: normal vol, ~5.5 h
    states, _ = _feed(reg, 20000, 5400, vol, rng, px)  # then 1.5 h at the new vol
    assert states[-1] == expected


def test_regime_hysteresis_no_flapping() -> None:
    reg = Regime(min_dwell=60.0)
    switches = 0
    prev = reg.state
    for i in range(2000):
        s = 0.79 if i % 2 else 0.82  # oscillates around the enter-wild threshold
        reg._transition(float(i), s)
        switches += reg.state != prev
        prev = reg.state
    assert reg.state == WILD and switches == 1
    for i in range(2000, 2400):
        reg._transition(float(i), 0.24 if i % 2 else 0.34)  # inside the calm hysteresis band
    assert reg.n_switches == 3  # wild -> normal -> calm, then it holds
    assert reg.state == CALM
    assert NORMAL == 1
