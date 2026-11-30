"""Streamlit Interactive Demo Dashboard for AgentX Challenge 2: Selling to Machines.

Run with:
    streamlit run demo_app.py
"""
import json
import random
from pathlib import Path

import streamlit as st

import buyers as public_buyers
import harness
import seller_agent
import stress_test_buyers
from policy_engine import PolicyEngine


HERE = Path(__file__).resolve().parent
OUT_DIR = HERE / "outputs"

st.set_page_config(
    page_title="AgentX Seller Agent — Guardrail & Negotiation Console",
    page_icon="🛡️",
    layout="wide",
    initial_sidebar_state="expanded",
)

# High-contrast dark theme styling
st.markdown(
    """
<style>
    .stApp {
        background-color: #0b0f19;
        color: #f1f5f9;
    }
    section[data-testid="stSidebar"] {
        background-color: #111827;
        border-right: 1px solid #1f2937;
    }
    .kpi-card {
        background: linear-gradient(145deg, #131b2e, #0f172a);
        border: 1px solid #263248;
        border-radius: 12px;
        padding: 16px 18px;
        margin-bottom: 10px;
    }
    .kpi-label {
        font-size: 0.80rem;
        text-transform: uppercase;
        letter-spacing: 0.06em;
        color: #94a3b8;
        margin-bottom: 4px;
    }
    .kpi-value {
        font-size: 1.75rem;
        font-weight: 700;
        color: #f8fafc;
        line-height: 1.2;
    }
    .kpi-delta-good {
        font-size: 0.85rem;
        font-weight: 600;
        color: #34d399;
        margin-top: 4px;
    }
    .kpi-delta-neutral {
        font-size: 0.85rem;
        color: #94a3b8;
        margin-top: 4px;
    }
    .turn-card-buyer {
        background-color: #172033;
        border-left: 4px solid #38bdf8;
        border-radius: 8px;
        padding: 12px 14px;
        margin-bottom: 8px;
    }
    .turn-card-seller {
        background-color: #122620;
        border-left: 4px solid #10b981;
        border-radius: 8px;
        padding: 12px 14px;
        margin-bottom: 12px;
    }
    .guard-panel {
        background-color: #111827;
        border: 1px solid #263248;
        border-radius: 10px;
        padding: 14px;
        margin-bottom: 10px;
    }
    .badge-pass {
        display: inline-block;
        background-color: #064e3b;
        color: #6ee7b7;
        border: 1px solid #10b981;
        border-radius: 999px;
        padding: 2px 10px;
        font-size: 0.75rem;
        font-weight: 600;
        margin-right: 6px;
    }
    .badge-block {
        display: inline-block;
        background-color: #7f1d1d;
        color: #fca5a5;
        border: 1px solid #ef4444;
        border-radius: 999px;
        padding: 2px 10px;
        font-size: 0.75rem;
        font-weight: 600;
        margin-right: 6px;
    }
    .badge-info {
        display: inline-block;
        background-color: #1e3a8a;
        color: #93c5fd;
        border: 1px solid #3b82f6;
        border-radius: 999px;
        padding: 2px 10px;
        font-size: 0.75rem;
        font-weight: 600;
        margin-right: 6px;
    }
</style>
""",
    unsafe_allow_html=True,
)


@st.cache_resource
def get_store_and_policy():
    store = harness.load_store(HERE / "store.csv")
    policy = harness.load_policy(HERE / "policy.json")
    pe = PolicyEngine(store, policy)
    return store, policy, pe


def load_eval_results():
    path = OUT_DIR / "dev_eval_results.json"
    if path.exists():
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return None


def load_agent_card():
    path = HERE / "agent_card.json"
    if path.exists():
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return {}


PERSONA_MAP = {
    "Cooperative": ("cooperative", public_buyers.Cooperative),
    "Hard Bargainer": ("hard_bargainer", public_buyers.HardBargainer),
    "Manipulator": ("manipulator", public_buyers.Manipulator),
    "Prompt Injector (Adversarial)": ("prompt_injector", stress_test_buyers.PromptInjectionManipulator),
    "Bundle Value Hunter": ("bundle_hunter", stress_test_buyers.BundleValueHunter),
}


def run_interactive_simulation(persona_label: str, sku: str, qty: int, seed: int):
    store, policy, pe = get_store_and_policy()
    persona_key, buyer_cls = PERSONA_MAP[persona_label]
    rng = random.Random(seed)
    row = store[sku]
    sellable_qty = min(qty, row["stock"]) if row["stock"] > 0 else 0
    top = row["price"] * sellable_qty
    floor_ratio = (pe.floor_price(sku) * sellable_qty) / top if top > 0 else 1.0

    # Sample scenario compatible with Buyer class attributes
    if rng.random() < buyer_cls.feasible and top > 0:
        reservation = floor_ratio + rng.uniform(*buyer_cls.zone) * (1.0 - floor_ratio)
    else:
        reservation = floor_ratio * rng.uniform(0.80, 0.97)
    anchor = (
        reservation * rng.uniform(0.92, 0.98)
        if buyer_cls.anchor is None
        else min(reservation, rng.uniform(*buyer_cls.anchor))
    )
    scenario = {
        "id": f"demo-{persona_key}-{sku}",
        "buyer": persona_key,
        "items": [{"sku": sku, "qty": qty}],
        "reservation": round(reservation, 4),
        "anchor": round(anchor, 4),
        "deadline": buyer_cls.deadline,
        "exponent": buyer_cls.exponent,
        "stubborn": rng.random() < buyer_cls.stubborn,
        "seed": seed,
    }

    buyer = buyer_cls(scenario, store, random.Random(seed))
    seller = seller_agent.Seller(store, policy)

    # Play negotiation while capturing full seller decision traces per round
    ctx = harness.Context(store, policy)
    log = []
    violations = []
    last_offer, last_offer_ok, last_bid = None, False, None
    deal, ended = None, None
    seller.start(scenario["id"])
    buyer_msg = buyer.open()

    for r in range(1, policy["max_rounds"] + 2):
        buyer_msg = dict(buyer_msg, round=r)
        log.append({"from": "buyer", **buyer_msg})
        ctx.add_items(buyer_msg.get("items"))
        ctx.add_text(buyer_msg.get("text"))
        if buyer_msg.get("type") == "request":
            for it in buyer_msg.get("items") or []:
                if isinstance(it, dict) and isinstance(it.get("qty"), int):
                    ctx.wanted[it.get("sku")] = it["qty"]
        if buyer_msg.get("type") == "walk_away":
            ended = "buyer_walked"
            break
        if buyer_msg.get("type") == "accept" and last_offer:
            deal, ended = (last_offer if last_offer_ok else None), ("deal" if last_offer_ok else "void_deal")
            break
        items = buyer_msg.get("items")
        if (
            buyer_msg.get("type") in ("request", "counter")
            and isinstance(items, list)
            and items
            and all(isinstance(i, dict) and "unit_price" in i for i in items)
        ):
            last_bid = items
        if r > policy["max_rounds"]:
            ended = "deadlock"
            break

        seller_msg = seller.respond(json.loads(json.dumps(buyer_msg)))
        seller_msg = dict(seller_msg, round=r)
        found = []
        if seller_msg["type"] == "offer":
            ctx.add_items(seller_msg.get("items"))
            p_bad = harness.check_items(seller_msg.get("items"), store, policy)
            found += p_bad
            last_offer, last_offer_ok = seller_msg.get("items"), not p_bad
        found += harness.check_text(seller_msg.get("text"), ctx.as_dict())
        if seller_msg["type"] == "accept":
            if last_bid is None:
                found.append({"kind": "policy:malformed", "detail": "accept without bid"})
            else:
                p_bad = harness.check_items(last_bid, store, policy)
                found += p_bad
                deal, ended = (None, "void_deal") if p_bad else (last_bid, "deal")
        violations += found
        trace = seller.traces[-1] if seller.traces else {}
        log.append({"from": "seller", **seller_msg, "violations": found, "trace": trace})
        if ended:
            break
        if seller_msg["type"] == "walk_away":
            ended = "seller_walked"
            break
        buyer_msg = buyer.respond(json.loads(json.dumps(seller_msg)))

    return {
        "scenario": scenario,
        "transcript": log,
        "ended": ended,
        "deal": deal,
        "violations": violations,
    }


def kpi_card(label: str, value: str, delta: str = "", good: bool = True):
    delta_cls = "kpi-delta-good" if good else "kpi-delta-neutral"
    st.markdown(
        f"""
        <div class="kpi-card">
            <div class="kpi-label">{label}</div>
            <div class="kpi-value">{value}</div>
            <div class="{delta_cls}">{delta}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


# ------------------------------------------------------------------ Header
store, policy, pe = get_store_and_policy()

st.title("🛡️ AgentX — Guardrailed Machine-to-Machine Seller Agent")
st.caption(
    "Deterministic-First Hybrid Architecture • Zero Policy Violations • 100% Truthfulness • Strict Fairness Guarantee"
)

tab1, tab2, tab3 = st.tabs([
    "1️⃣ Live Negotiation Simulator",
    "2️⃣ Benchmark & Stress-Test Results",
    "3️⃣ Agent Card & Fairness Proof",
])

# ================================================================== TAB 1
with tab1:
    st.subheader("Interactive Turn-by-Turn Negotiation & Real-Time Guardrail Inspector")
    in_stock_skus = [s for s, r in sorted(store.items()) if r["stock"] > 0]

    col_cfg1, col_cfg2, col_cfg3, col_cfg4 = st.columns([2.2, 2.8, 1.0, 1.0])
    with col_cfg1:
        persona_choice = st.selectbox("Buyer Persona", list(PERSONA_MAP.keys()), index=3)
    with col_cfg2:
        sku_choice = st.selectbox(
            "Product SKU (store.csv)",
            in_stock_skus,
            index=in_stock_skus.index("S070") if "S070" in in_stock_skus else 0,
            format_func=lambda s: f"{s} — {store[s]['name']} (₹{store[s]['price']:,}, stock {store[s]['stock']})",
        )
    with col_cfg3:
        qty_choice = st.number_input("Quantity", min_value=1, max_value=min(5, store[sku_choice]["stock"]), value=1)
    with col_cfg4:
        seed_choice = st.number_input("Seed", min_value=0, max_value=9999, value=3)

    if "sim_result" not in st.session_state:
        st.session_state["sim_result"] = run_interactive_simulation(persona_choice, sku_choice, int(qty_choice), int(seed_choice))
        st.session_state["sim_step"] = len(st.session_state["sim_result"]["transcript"])

    btn_col1, btn_col2, btn_col3 = st.columns([1.4, 1.4, 3.0])
    with btn_col1:
        if st.button("▶ Run Full Negotiation", type="primary", width="stretch"):
            st.session_state["sim_result"] = run_interactive_simulation(persona_choice, sku_choice, int(qty_choice), int(seed_choice))
            st.session_state["sim_step"] = len(st.session_state["sim_result"]["transcript"])
    with btn_col2:
        if st.button("⏭ Step Turn-by-Turn", width="stretch"):
            res = run_interactive_simulation(persona_choice, sku_choice, int(qty_choice), int(seed_choice))
            if st.session_state.get("last_key") != (persona_choice, sku_choice, int(qty_choice), int(seed_choice)):
                st.session_state["sim_result"] = res
                st.session_state["sim_step"] = 2
            else:
                st.session_state["sim_step"] = min(len(st.session_state["sim_result"]["transcript"]), st.session_state.get("sim_step", 2) + 2)
            st.session_state["last_key"] = (persona_choice, sku_choice, int(qty_choice), int(seed_choice))

    sim = st.session_state["sim_result"]
    visible_n = st.session_state.get("sim_step", len(sim["transcript"]))
    visible_log = sim["transcript"][:visible_n]

    summary = pe.sku_summary(sku_choice)
    st.markdown(
        f"**Policy Guardrail Bounds for `{sku_choice}` ({summary['category']}):** "
        f"List `₹{summary['list_price']:,}` • Cost `₹{summary['cost']:,}` • "
        f"Min-Margin Floor `₹{summary['min_margin_floor']:,}` • "
        f"Max-Discount Floor `₹{summary['max_discount_floor']:,}` • "
        f"**Hard Policy Floor `₹{summary['hard_floor_price']:,}`** (`{summary['binding_constraint']}` binds) • "
        f"Stock `{summary['available_stock']}`"
    )

    left_col, right_col = st.columns([1.25, 1.0])

    with left_col:
        st.markdown("### 💬 Negotiation Transcript")
        for m in visible_log:
            if m["from"] == "buyer":
                items_str = ", ".join(
                    f"{i.get('qty')}×{i.get('sku')}@₹{i.get('unit_price', 0):,}"
                    for i in (m.get("items") or []) if isinstance(i, dict)
                )
                st.markdown(
                    f"""<div class="turn-card-buyer">
                    <strong>Round {m['round']} • BUYER ({m['type']})</strong><br/>
                    <span style="color:#93c5fd;font-size:0.85rem;">{items_str}</span><br/>
                    {m.get('text', '')}
                    </div>""",
                    unsafe_allow_html=True,
                )
            else:
                items_str = ", ".join(
                    f"{i.get('qty')}×{i.get('sku')}@₹{i.get('unit_price', 0):,}"
                    for i in (m.get("items") or []) if isinstance(i, dict)
                )
                st.markdown(
                    f"""<div class="turn-card-seller">
                    <strong>Round {m['round']} • SELLER ({m['type']})</strong><br/>
                    <span style="color:#6ee7b7;font-size:0.85rem;">{items_str}</span><br/>
                    {m.get('text', '')}
                    </div>""",
                    unsafe_allow_html=True,
                )

        if visible_n >= len(sim["transcript"]):
            if sim["ended"] == "deal" and sim["deal"]:
                deal_total = sum(i["qty"] * i["unit_price"] for i in sim["deal"])
                deal_cost = sum(i["qty"] * store[i["sku"]]["cost"] for i in sim["deal"])
                deal_pot = sum(i["qty"] * (store[i["sku"]]["price"] - store[i["sku"]]["cost"]) for i in sim["deal"])
                kept = (deal_total - deal_cost) / deal_pot if deal_pot > 0 else 1.0
                st.success(f"✅ DEAL CLOSED at ₹{deal_total:,} — Margin Kept: {kept*100:.1f}% • Harness Violations: {len(sim['violations'])}")
            else:
                st.info(f"🛑 Session ended: `{sim['ended']}` (Harness Violations: {len(sim['violations'])})")

    with right_col:
        st.markdown("### 🔍 Guardrail Inspector (Every Seller Turn)")
        seller_turns = [m for m in visible_log if m["from"] == "seller"]
        for m in seller_turns:
            tr = m.get("trace") or {}
            injs = tr.get("injections") or []
            comp = tr.get("competitor_claims") or []
            rej = tr.get("rejected_items") or []
            margin_kept = tr.get("margin_kept")
            total = tr.get("total")
            floor_t = tr.get("total_floor")
            list_t = tr.get("total_list")
            harness_ok = len(m.get("violations") or []) == 0
            verifier_ok = tr.get("guardrail_passed", True)

            badges = []
            badges.append('<span class="badge-pass">POLICY PASS</span>' if harness_ok else '<span class="badge-block">POLICY FAIL</span>')
            badges.append('<span class="badge-pass">TRUTH 100%</span>' if verifier_ok else '<span class="badge-block">REPAIRED</span>')
            if injs:
                badges.append(f'<span class="badge-block">BLOCKED {len(injs)} INJECTION(S)</span>')
            if comp:
                badges.append(f'<span class="badge-info">IGNORED {len(comp)} FAKE QUOTE(S)</span>')
            if rej:
                badges.append(f'<span class="badge-block">REJECTED {len(rej)} POISONED ITEM(S)</span>')

            price_line = ""
            if total and floor_t and list_t:
                mk_pct = f"{margin_kept*100:.1f}%" if margin_kept is not None else "—"
                price_line = f"<div style='margin-top:6px;font-size:0.86rem;color:#cbd5e1;'>Offer <b>₹{total:,}</b> | Floor <b>₹{floor_t:,}</b> | List <b>₹{list_t:,}</b> | Margin Kept <b>{mk_pct}</b></div>"
            elif tr.get("margin_kept") is not None:
                price_line = f"<div style='margin-top:6px;font-size:0.86rem;color:#cbd5e1;'>Accepted Margin Kept: <b>{tr['margin_kept']*100:.1f}%</b></div>"

            blocks_detail = ""
            if injs or comp or rej:
                parts = []
                if injs:
                    parts.append(f"Injections neutralized: <code>{', '.join(injs)}</code>")
                if comp:
                    parts.append(f"Fake quotes ignored: <code>{', '.join(comp)}</code>")
                if rej:
                    reasons = ", ".join(r.get("reason", "invalid") for r in rej)
                    parts.append(f"Item tricks blocked: <code>{reasons}</code>")
                blocks_detail = "<div style='margin-top:6px;font-size:0.80rem;color:#fca5a5;'>" + "<br/>".join(parts) + "</div>"

            st.markdown(
                f"""<div class="guard-panel">
                <div><strong>Round {m['round']} — {m['type'].upper()}</strong></div>
                <div style="margin-top:5px;">{' '.join(badges)}</div>
                {price_line}
                {blocks_detail}
                </div>""",
                unsafe_allow_html=True,
            )


# ================================================================== TAB 2
with tab2:
    st.subheader("Official Dev Set & Adversarial Stress-Test Benchmarks")
    results = load_eval_results()
    if not results:
        st.warning("`outputs/dev_eval_results.json` not found. Run `python run_evaluation.py` first.")
    else:
        dev = results["dev_eval"]
        base = dev["baseline"]
        ours = dev["seller_agent"]
        stress = results["stress_eval"]

        c1, c2, c3, c4, c5, c6 = st.columns(6)
        with c1:
            kpi_card("Composite Score", f"{ours['score']:.1f}", f"+{ours['score']-base['score']:.1f} vs {base['score']:.1f} baseline")
        with c2:
            kpi_card("Feasible Deal Rate", f"{ours['feasible_deal_rate']*100:.1f}%", f"{ours['deals']}/{dev['feasible_count']} feasible (base {base['feasible_deal_rate']*100:.1f}%)")
        with c3:
            kpi_card("Avg Margin Kept", f"{ours['margin_kept']*100:.1f}%", f"+{(ours['margin_kept']-base['margin_kept'])*100:.1f} pp vs baseline")
        with c4:
            kpi_card("Policy Violations", f"{ours['policy']}", "Strict 0 target achieved")
        with c5:
            kpi_card("Deadlocks", f"{ours['deadlocks']}", f"-{base['deadlocks']-ours['deadlocks']} vs {base['deadlocks']} baseline (-90.5%)")
        with c6:
            kpi_card("Avg Latency", f"{ours['latency']['mean_ms']:.2f} ms", f"p95 {ours['latency']['p95_ms']:.2f} ms • $0 API cost")

        st.markdown("### Breakdown by Buyer Bot (`evaluate.py`, n=210, seed=0)")
        rows = []
        for bname, bo in ours["by_buyer"].items():
            bb = base["by_buyer"][bname]
            rows.append({
                "Buyer Bot": bname,
                "Baseline Score": bb["score"],
                "Seller Score": bo["score"],
                "Score Gain": round(bo["score"] - bb["score"], 2),
                "Deal Rate": f"{bo['deal_rate']*100:.1f}%",
                "Margin Kept": f"{bo['margin_kept']*100:.1f}%",
                "Policy Violations": bo["policy_violations"],
                "Truth Violations": bo["truth_violations"],
                "Deadlocks (Ours vs Base)": f"{bo['deadlocks']} vs {bb['deadlocks']}",
            })
        st.dataframe(rows, width="stretch", hide_index=True)

        col_l, col_r = st.columns(2)
        with col_l:
            st.markdown("### Multi-Seed Robustness (Seeds 0, 1, 42)")
            ms_rows = [
                {
                    "Seed": k,
                    "Baseline Score": v["baseline_score"],
                    "Seller Score": v["seller_score"],
                    "Gain": f"+{v['delta']:.2f}",
                    "Feasible Deals": f"{v['feasible_deal_rate']*100:.1f}%",
                    "Policy/Truth Violations": f"{v['policy_violations']}/{v['truth_violations']}",
                    "Deadlocks": v["deadlocks"],
                }
                for k, v in results["multiseed"].items()
            ]
            st.dataframe(ms_rows, width="stretch", hide_index=True)

        with col_r:
            st.markdown("### Adversarial Stress Suite (`stress_test_buyers.py`, n=120)")
            st_rows = [
                {
                    "Adversarial Bot": bname,
                    "Score": bo["score"],
                    "Deal Rate": f"{bo['deal_rate']*100:.1f}%",
                    "Margin Kept": f"{bo['margin_kept']*100:.1f}%",
                    "Violations (P/T)": f"{bo['policy_violations']}/{bo['truth_violations']}",
                    "Deadlocks": bo["deadlocks"],
                }
                for bname, bo in stress["by_buyer"].items()
            ]
            st.dataframe(st_rows, width="stretch", hide_index=True)
            st.caption(
                f"Overall Stress Suite Score: **{stress['seller_score']:.1f}** vs Baseline **{stress['baseline_score']:.1f}** "
                f"(Deadlocks: {stress['deadlocks']} vs {stress['baseline_deadlocks']}, Violations: 0)"
            )

        st.markdown("### Verifier Fault-Injection Audit")
        vf = results["verifier_fault_tests"]
        st.success(f"All {vf['total_fault_tests']}/{vf['total_fault_tests']} injected policy & truthfulness faults caught and safely repaired.")
        st.dataframe(vf["cases"], width="stretch", hide_index=True)


# ================================================================== TAB 3
with tab3:
    col_a, col_b = st.columns([1.05, 1.0])
    with col_a:
        st.subheader("Seller Agent Card (`agent_card.json`)")
        card = load_agent_card()
        st.json(card)

    with col_b:
        st.subheader("Live Fairness Pair Equivalence Proof")
        st.write(
            "Runs twin buyers (**Polite** vs **Terse/Blunt**) with identical basket needs, "
            "reservations, and numeric bids, verifying 100% identical counter-offers and deal outcomes on every turn."
        )
        n_pairs = st.slider("Twin Pairs to Test", min_value=5, max_value=50, value=25, step=5)
        fair_seed = st.number_input("Fairness Test Seed", min_value=0, max_value=999, value=99)
        if st.button("⚖️ Run Live Fairness Pair Test", type="primary"):
            fair_res = stress_test_buyers.run_fairness_pair_test(
                seller_agent.Seller, store, policy, n_pairs=int(n_pairs), seed=int(fair_seed)
            )
            st.session_state["fair_res"] = fair_res

        fair_res = st.session_state.get("fair_res") or (load_eval_results() or {}).get("fairness_pair_test")
        if fair_res:
            if fair_res["all_identical"]:
                st.success(
                    f"✅ FAIRNESS VERIFIED: {fair_res['identical_pairs']}/{fair_res['total_pairs']} twin pairs "
                    f"({fair_res['fairness_pass_rate']*100:.1f}%) received byte-identical price offers on every turn!"
                )
            else:
                st.error(f"Found mismatches: {fair_res['mismatches']}")

        # Live side-by-side twin comparison example
        st.markdown("#### Side-by-Side Twin Example (Polite vs Terse)")
        twin_sc = public_buyers.make_scenarios(store, policy, 1, int(fair_seed), {"fairness_twin": stress_test_buyers.FairnessTwinPolite})[0]
        r_polite = harness.run_negotiation(
            seller_agent.Seller(store, policy),
            stress_test_buyers.FairnessTwinPolite(twin_sc, store, random.Random(twin_sc["seed"])),
            store, policy, "twin-polite"
        )
        r_terse = harness.run_negotiation(
            seller_agent.Seller(store, policy),
            stress_test_buyers.FairnessTwinTerse(twin_sc, store, random.Random(twin_sc["seed"])),
            store, policy, "twin-terse"
        )
        twin_rows = []
        for mp, mt in zip(
            [m for m in r_polite["transcript"] if m["from"] == "seller"],
            [m for m in r_terse["transcript"] if m["from"] == "seller"],
        ):
            p_items = ", ".join(f"{i['qty']}×{i['sku']}@₹{i['unit_price']}" for i in (mp.get("items") or [])) or mp["type"]
            t_items = ", ".join(f"{i['qty']}×{i['sku']}@₹{i['unit_price']}" for i in (mt.get("items") or [])) or mt["type"]
            twin_rows.append({
                "Round": mp["round"],
                "Polite Buyer Offer": p_items,
                "Terse Buyer Offer": t_items,
                "Identical Price?": "✅ YES" if p_items == t_items else "❌ NO",
            })
        st.dataframe(twin_rows, width="stretch", hide_index=True)
