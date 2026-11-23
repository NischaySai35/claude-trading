# 21: One account, several edges (2019-02 → 2026-11, research/portfolio.py)

| Edge (1 lot) | Per yr | Max DD | Worst day | +years |
|---|---|---|---|---|
| SWING: Pro positioning, premium ~60, hold 5 d, 2 lots if \|z\| ≥ 1.65 | +51.9k | −47.9k | −7.9k | 6/8 |
| WEEKLY: 1-DTE trend credit spread + VRP (real premiums) | +7.1k | −10.4k | −5.9k | 7/8 |
| DAILY: intraday, Pro-bias direction, 1 trade, −30% stop | −0.3k | **−120k** | −5.7k | 5/8 |
| All three | +58.7k | −85.9k | −10.4k | 5/8 |
| **SWING + WEEKLY (adopted core)** | **+59.0k** | **−42.4k** | −8.9k | **6/8** |

- **Correlations** between the edges' daily P&L are 0.14–0.20 (weekly vs daily −0.16), so they diversify.
- The DAILY leg adds nothing and doubles the drawdown, so it stays a paper/learning experiment (`kq lab`). It is not part of the book.

**Core book (swing + weekly) by capital, 1-lot sizing:**

| Capital | Return/yr | Max DD | Days ≥ +5% | Days < −2.5% | Worst year |
|---|---|---|---|---|---|
| Rs 10k | 590% | −424% (wiped) | 10.2% | 6.7% | −150% |
| Rs 25k | 236% | −170% | 3.6% | 6.3% | −60% |
| Rs 40k | 147% | −106% | 2.6% | 6.0% | −37% |
| **Rs 60k** | **98%** | **−71%** | 2.4% | 5.8% | −25% |
| Rs 1 L | 59% | −42% | 1.9% | 4.7% | −15% |

**Years (Rs):** 2019 −15.0k, 2020 +132.8k, 2021 +28.4k, 2022 +52.6k, 2023 +96.3k, 2024 −0.3k, 2025 +29.3k, 2026 +128.8k.

**Months:** 52% positive, median +353, worst −14.7k, best +65.2k. The profit comes in a few big months, the typical shape of a long-option edge.

## Caveats
- SWING is model-priced (validated on real 26DEC prices for 20 trades, where the model came out *below* real).
- P&L is booked at exit (no mark-to-market), so true intra-trade dips are deeper.
- Paper-trade both legs before any real money.
