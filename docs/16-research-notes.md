# 16: What the open-source world says (research, 2026-11-23) and what we took from it

| Source | What it is | Lesson | Used here |
|---|---|---|---|
| [Microsoft Qlib](https://github.com/microsoft/qlib/blob/main/README.md) ([benchmarks](https://www.Github.com/microsoft/qlib/blob/main/examples/benchmarks)) | The most-used open-source quant research platform | The standard strong baseline is **Alpha158 features + LightGBM**, judged by out-of-sample IC/ICIR | `ml/alpha.py`: Alpha158-style minute features (KMID/KLEN/KUP/KLOW, ROC/MA/STD/MAX/MIN/RSV/CNTP/SUMP/BETA/CORR over 5–60 min) + bank, VIX, day structure → LightGBM |
| [Kronos (shiyu-coder)](https://github.com/shiyu-coder/Kronos), [arXiv 2508.02739](https://arxiv.org/abs/2508.02739) | Foundation model for candlesticks, pre-trained on 12B+ K-lines from 45 exchanges. MIT license, on Hugging Face (NeoQuasar/Kronos-small) | Promising for volatility and synthetic data. Needs PyTorch | Not yet. Candidate experiment as an extra signal |
| [Re(Visiting) Time Series Foundation Models in Finance, arXiv 2511.18578](https://arxiv.org/html/2511.18578v1) | 34 years, 94 countries | Off-the-shelf Chronos/TimesFM **underperform LightGBM/CatBoost** at forecasting returns zero-shot | Chose LightGBM first |
| López de Prado, *Advances in Financial ML*; [mlfinlab](https://github.com/s3bs/mlfinlab), [fynance labels](https://fynance.readthedocs.io/en/latest/features.labels.html) | The standard financial-ML methods | **Triple-barrier labels**, **meta-labeling**, **purged/embargoed CV** (labels look ahead, so training must not overlap test) | Triple-barrier labels + purged monthly walk-forward (1-day embargo) in `ml/alpha.py`. The meta-labeler already exists in `ml/meta.py` |
| [AI4Finance FinRL / FinGPT](https://github.com/AI4Finance-Foundation) | Reinforcement-learning and finance-LLM frameworks | RL is research-grade and easy to overfit. FinGPT needs paid or large compute for news | Not adopted (no paid AI; overfit risk) |
| [TradingQnA 9:20 straddle](https://tradingqna.com/t/reports-of-the-death-of-920-short-straddle-are-greatly-exaggerated/179061), [Univ. of Vaasa NIFTY options thesis](https://osuva.uwasa.fi/server/api/core/bitstreams/8a34262d-fdad-4af1-8f84-34f088e86a3a/content), [AlgoTest straddle guide](https://algotest.in/blog/short-straddle-strategy/) | Indian option-selling practice and evidence | Short straddles are popular, but NIFTY weekly straddles showed **negative Sharpe 2021–24**. Selling needs defined risk + a volatility filter | Supports the VRP-filtered **iron condor** path (docs/12) over naked selling |
| [SPX 0DTE selling (thunderscarf)](https://github.com/thunderscarf/SPX_0DTE_Options_Selling_Public) | US 0DTE selling code | Same idea, US market | Reference only |

## Takeaways for this project
1. Replace hand-picked signal weights with a **learned model** validated walk-forward. That's the Qlib way: `kq ml-train`, then the `ml` persona in `kq lab-synth`.
2. Judge any model by **out-of-sample** IC and, finally, **Rs per trade after costs**.
3. Foundation models (Kronos) are experiments, not the base.
4. Option selling only with defined risk (condor/spread) and a VRP filter.
