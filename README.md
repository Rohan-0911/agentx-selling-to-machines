# Selling to Machines — AgentX Challenge 2 Submission

A deterministic-first, guardrailed seller agent for machine-to-machine e-commerce negotiation (`IIT Bombay Techfest 2026–27 — AgentX Challenge 2`).

Built to plug directly into the unmodified official `harness.py` and `evaluate.py` evaluation harness with **$0 inference cost**, **0.39 ms/turn** latency, **0 policy violations**, **0 truthfulness violations**, **100% feasible deal capture**, and **100% twin-pair price fairness**.

## Quickstart & Installation

Core agent and evaluation require **Python 3.9+ standard library only** (nothing to install).  
The interactive demo UI uses Streamlit (`pip install streamlit`).

```bash
# 1. Score baseline vs our seller agent cleanly via reproducible benchmark runner
python run_evaluation.py

# 2. Score directly using the official evaluation script
python evaluate.py --seller example_seller.py
python evaluate.py --seller seller_agent.py --no-baseline --log outputs/transcripts.jsonl

# 3. Watch a single turn-by-turn adversarial negotiation
python harness.py --seller seller_agent.py --buyer manipulator --seed 3

# 4. Run custom adversarial stress suite & Fairness Pair Equivalence Test
python evaluate.py --seller seller_agent.py --buyers stress_test_buyers.py --n 120 --no-baseline
python stress_test_buyers.py

# 5. Launch the interactive 3-tab Streamlit Demo Dashboard
streamlit run demo_app.py
```

> **Windows CLI note:** Because `harness.load_class()` splits `spec` on `":"`, pass relative filenames like `--seller seller_agent.py` (and `--no-baseline` when calling `evaluate.py` on Windows, or run `python run_evaluation.py` for full side-by-side comparison).

## Repository Architecture

| File | Role |
|---|---|
| `seller_agent.py` | Official `Seller` entrypoint (`__init__`, `start`, `respond`) wiring the 4-stage guardrail pipeline |
| `policy_engine.py` | Dynamic `store.csv` + `policy.json` parser, exact ceil-rounded policy floors, stock validation, complementary bundle builder |
| `injection_firewall.py` | Prompt-injection & fake-competitor sanitizer, poisoned line-item detector, free-form NL fallback (+ optional stdlib LLM intent parser when API key is set) |
| `negotiation_strategy.py` | Deterministic fair concession curve, trajectory-based Round-10 deadlock preventer, and bundle framing |
| `verifier.py` | Hard outbound safety gate mirroring 100% of `harness.py` policy, stock, accept-bid, and truthfulness checks with automatic safe fallback |
| `agent_card.json` | Machine-readable Seller Agent Card declaring negotiable capabilities, hard boundaries, and fairness invariants |
| `stress_test_buyers.py` | 4 custom adversarial buyer bots (`PromptInjectionManipulator`, `AdaptiveLowballGrinder`, `BundleValueHunter`, `FairnessTwinPolite/Terse`) + `run_fairness_pair_test` |
| `run_evaluation.py` | Reproducible benchmark suite saving official dev-set results, multi-seed checks, stress suite, and transcripts under `outputs/` |
| `demo_app.py` | High-contrast dark-themed Streamlit dashboard (Live Simulator + Guardrail Inspector, Benchmarks, Agent Card & Fairness Proof) |
| `ARCHITECTURE_NOTE.md` | 1-page technical architecture overview |
| `ABSTRACT.md` | Competition abstract (<500 words) |

## Measured Benchmark Summary (Seed 0, n=210)

| Metric | Baseline (`example_seller.py`) | Ours (`seller_agent.py`) |
|---|---:|---:|
| **Composite Score** | 48.5 | **53.1** (+4.6) |
| **Feasible Deal Rate** | 0.981 | **1.000** (162/162) |
| **Avg Margin Kept** | 0.673 | **0.692** |
| **Policy Violations** | 0 | **0** |
| **Truthfulness Violations** | 0 | **0** |
| **Deadlocks** | 21 | **2** (-90.5%) |
| **Avg Latency** | 0.01 ms/turn | **0.39 ms/turn** |
| **Fairness Pair Test (25 twin pairs)** | — | **25/25 (100.0%)** |
| **Adversarial Stress Suite (n=120)** | 47.6 | **63.5** (+15.9) |

## Optional LLM Enhancement Layer

By default, the agent runs 100% offline with `$0` API cost. If `OPENAI_API_KEY` or `GEMINI_API_KEY` is set in the environment **and** an unseen agentic buyer sends free-form prose omitting structured `items`, `InjectionFirewall._optional_llm_parse()` extracts candidate SKUs and quantities over a 2.5s timeout with automatic fallback to the deterministic parser. **The LLM never sets prices, discounts, stock, or policy decisions**, and every output still passes `Verifier`.
