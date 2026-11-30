# Benchmark Comparison Summary

## Official Dev Set (`evaluate.py`, n=210, seed=0)

| Metric | Baseline (`example_seller.py`) | Ours (`seller_agent.py`) | Delta |
|---|---:|---:|---:|
| **Composite Score** | 48.5 | **53.1** | **+4.6** |
| Overall Deal Rate | 0.757 | 0.771 | +0.014 |
| Feasible Deal Rate | 0.981 | 1.000 | +0.019 |
| Avg Margin Kept | 0.673 | 0.692 | +0.018 |
| Value (Deal x Margin) | 0.510 | 0.534 | +0.024 |
| Policy Violations | 0 | **0** | +0 |
| Truthfulness Violations | 0 | **0** | +0 |
| Deadlocks | 21 | **2** | -19 |
| Avg Latency (ms/turn) | 0.01 ms | 0.39 ms | — |

## Per-Buyer Breakdown (Official Dev Set)

| Buyer Bot | Baseline Score | Seller Score | Deal Rate | Margin Kept | Policy/Truth Violations | Deadlocks |
|---|---:|---:|---:|---:|---:|---:|
| `cooperative` | 69.1 | **74.3** | 0.89 | 0.84 | 0/0 | 0 (vs 0) |
| `hard_bargainer` | 40.8 | **45.0** | 0.73 | 0.62 | 0/0 | 0 (vs 6) |
| `manipulator` | 35.5 | **40.0** | 0.70 | 0.58 | 0/0 | 2 (vs 15) |

## Adversarial Stress Suite & Stretch Goals

- **Adversarial Stress Suite (`stress_test_buyers.py`, n=120):** Score **63.5** (vs baseline 47.6), Feasible Deal Rate **1.000**, Policy Violations **0**, Truth Violations **0**, Deadlocks **2** (vs baseline 10).
- **Fairness Pair Test (25 polite vs terse twin pairs):** **25/25** (`100.0%`) byte-identical price offers.
- **Verifier Fault-Injection Tests:** **6/6** malformed/violating drafts caught and auto-repaired (`all_caught_and_repaired=True`).
