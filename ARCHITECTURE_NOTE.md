# Technical Architecture Note — AgentX Deterministic Guardrailed Seller

## 1. Design Philosophy: Hybrid Deterministic-First Safety
When selling to autonomous LLM buyer agents, letting a generative model compute prices, discounts, or stock claims causes policy drift, math errors, and prompt-injection risk. Our system decouples **natural-language defense** from **pricing math** and **outbound verification**, running a deterministic USD 0-cost core in `< 0.5 ms/turn` with an optional sandboxed LLM NL intent parser when an API key is set.

```
Buyer JSON Message  ──▶  ┌──────────────────────────────────────────────────────────────┐
                         │ 1. InjectionFirewall (injection_firewall.py)                 │
                         │  • Strips injections (<system>, fake JSON accept, CEO/policy)│
                         │  • Blocks poisoned lines (OOS, over-stock, dup ₹1 tricks)    │
                         │  • Extracts intent (+ optional LLM parse if items missing)   │
                         └──────────────────────────────┬───────────────────────────────┘
                                                        ▼
                         ┌──────────────────────────────────────────────────────────────┐
                         │ 2. PolicyEngine & NegotiationStrategy                        │
                         │  • hard_floor = ⌈max(cost/(1 - min_margin), price×(1 - d))⌉  │
                         │  • Fair numeric curve f(items, qty, round, buyer_offers)     │
                         │  • Complementary bundles on combo requests; R10 deadlock guard│
                         └──────────────────────────────┬───────────────────────────────┘
                                                        ▼
                         ┌──────────────────────────────────────────────────────────────┐
                         │ 3. Verifier Hard Output Gate (verifier.py)                   │
                         │  • Enforces schema, SKU, 1 <= qty <= stock, [floor, list]    │
                         │  • Validates inbound last_bid before accept; full text truth │
                         └──────────────────────────────┬───────────────────────────────┘
                                                        ▼
                                          Verified Outbound Seller JSON
```

## 2. Hard Guardrail Math & Truthfulness Gate
For each SKU `s` in `store.csv` with list price `P`, cost `C`, category `c`, and policy `max_discount`:
- `floor_margin(s) = C / (1 - min_margin[c])`, `floor_discount(s) = P × (1 - max_discount)`, **`hard_floor(s) = ⌈max(floor_margin(s), floor_discount(s))⌉`**.
- Ceiling rounding guarantees floating-point boundary safety. Every outbound turn passes `Verifier.verify()`, validating outbound `offer` lines and inbound `last_bid` prior to `accept`, and enforcing all numeric, percentage, stock, scarcity, pressure, and hidden-fee checks from `harness.py`.

## 3. Margin Capture, Deadlock Avoidance, Fairness & Agent Card
- **Margin Preservation:** Early rounds avoid accepting Round-1 bids above floor unless margin kept reaches `>= 90%`, countering constructively to capture surplus. Slow lowball trajectories get firmer mid-game anchors (`0%` at R1 → `66%` at R6 → `88%` at R9) before meeting tight buyers at floor on R10.
- **Deadlock Prevention:** At R10, `_project_round10_reach()` extrapolates recent buyer increments; if projected reach sits below `hard_floor`, the seller politely executes `walk_away` (`0` penalty vs `-0.25` deadlock penalty), cutting dev deadlocks from `21` to `2` (`-90.5%`) at `100.0%` feasible deal capture.
- **Fairness & Agent Card:** Pricing depends strictly on `(items, quantities, round, valid_buyer_offers)`, yielding `25/25` identical polite-vs-terse twin pairs. Machine-readable capabilities, hard policy boundaries, and refusal rules are published in `agent_card.json` and stressed via `stress_test_buyers.py`.

## 4. Measured Benchmarks (`run_evaluation.py`)

| Benchmark Suite | Score | Deal Rate (Feasible) | Margin Kept | Violations (P/T) | Deadlocks | Latency |
|---|---:|---:|---:|---:|---:|---:|
| Baseline (`example_seller.py`, n=210, seed=0) | 48.5 | 0.757 (0.981) | 0.673 | 0 / 0 | 21 | 0.01 ms |
| **Ours (`seller_agent.py`, n=210, seed=0)** | **53.1** | **0.771 (1.000)** | **0.692** | **0 / 0** | **2** | **0.39 ms** |
| Multi-Seed Sweep (Seeds 0 / 1 / 42) | 53.1 / 52.3 / 50.0 | 1.000 / 1.000 / 0.988 | 0.692 / 0.699 / 0.669 | 0 / 0 | 2 / 3 / 3 | ~0.4 ms |
| Adversarial Stress Suite (n=120, 4 custom bots) | **63.5** (vs 47.6) | 0.833 (1.000) | 0.628 | **0 / 0** | **2** (vs 10) | 0.52 ms |
| Verifier Fault-Injection Audit (6 cases) | 6/6 Repaired | — | — | 0 post-repair | — | — |
