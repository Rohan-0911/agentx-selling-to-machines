"""Adaptive concession, bundle, deadlock & fairness controller.

Design principles:
1. Strict Fairness: Every pricing and acceptance calculation is a pure
   deterministic function of (items, quantities, round, valid_buyer_offers).
   Buyer wording, names, tone, or prompt injections never alter prices.
2. Margin Optimization: Early rounds hold firm and counter gently above low
   Round-1 bids instead of folding immediately; late rounds converge smoothly.
3. Deadlock Prevention: Round-10 trajectory projection separates plausible
   late-converging buyers (offered floor) from infeasible stubborn buyers
   (clean polite walk-away, avoiding the -0.25 deadlock penalty).
4. Smart Bundle Support: Supports multi-item basket bundle discounts and
   explicit complementary add-on bundle construction via PolicyEngine.
"""
import math
from typing import Dict, List, Optional, Tuple, Any


class NegotiationStrategy:
    """Deterministic, fair concession controller for one negotiation session."""

    def __init__(self, policy_engine, firewall):
        self.pe = policy_engine
        self.fw = firewall
        self.policy = policy_engine.policy
        self.store = policy_engine.store
        self.max_rounds = int(self.policy.get("max_rounds", 10))
        self.start("init")

    def start(self, negotiation_id: str):
        """Reset all per-session state."""
        self.negotiation_id = negotiation_id
        self.round_num = 0
        self.lines: Dict[str, int] = {}
        self.current_prices: Dict[str, int] = {}
        self.buyer_offers: List[float] = []
        self.buyer_archetype = "cooperative"
        self.last_offer_items: Optional[List[dict]] = None
        self.last_bid_items: Optional[List[dict]] = None
        self.decision_traces: List[dict] = []
        self.initialized = False
        self.bundle_proposed = False

    def process_turn(self, analysis: dict) -> dict:
        """Produce a seller response from sanitized firewall analysis."""
        self.round_num = int(analysis.get("round", self.round_num + 1))
        msg_type = analysis["type"]

        # Archetype tracked ONLY for explainability & polite text framing (NOT pricing -> strict fairness!)
        if analysis["buyer_tactic"] == "manipulator":
            self.buyer_archetype = "manipulator"
        elif analysis["buyer_tactic"] == "hard_bargainer" and self.buyer_archetype == "cooperative":
            self.buyer_archetype = "hard_bargainer"

        trace: Dict[str, Any] = {
            "round": self.round_num,
            "buyer_type": msg_type,
            "buyer_tactic": analysis["buyer_tactic"],
            "archetype": self.buyer_archetype,
            "injections": analysis["injections"],
            "competitor_claims": analysis["competitor_claims"],
            "rejected_items": analysis.get("rejected_items", []),
            "llm_used": analysis.get("llm_used", False),
            "bundle_proposed": False,
        }

        if msg_type == "accept":
            trace["action"] = "buyer_accepted"
            self.decision_traces.append(trace)
            return {"type": "message", "text": "Thank you for your purchase!", "_trace": trace}

        if msg_type == "walk_away":
            trace["action"] = "buyer_walked"
            self.decision_traces.append(trace)
            return {"type": "message", "text": "Thank you for your time.", "_trace": trace}

        if not self.initialized:
            self._initialize_lines(analysis)
            if not self.lines:
                trace["action"] = "walk_away_no_stock"
                self.decision_traces.append(trace)
                return {
                    "type": "walk_away",
                    "text": "Sorry, we don't have those items in stock right now.",
                    "_trace": trace,
                }
            self.initialized = True

        # Optional smart complementary add-on bundle ONLY when buyer explicitly asks for a combo/add-on suggestion
        if (
            not self.bundle_proposed
            and analysis["signals"].get("addon_bundle_request")
            and len(self.lines) == 1
        ):
            bundle = self.pe.construct_bundle(self.lines, concession_ratio=0.55, max_addons=1)
            if bundle:
                self.bundle_proposed = True
                for it in bundle["items"]:
                    sku = it["sku"]
                    self.lines[sku] = it["qty"]
                    self.current_prices[sku] = it["unit_price"]
                trace["action"] = "bundle_offer"
                trace["bundle_proposed"] = True
                trace["total"] = bundle["bundle_price"]
                trace["total_list"] = bundle["bundle_list_price"]
                trace["total_floor"] = bundle["bundle_floor"]
                trace["margin_kept"] = bundle["margin_kept"]
                self.decision_traces.append(trace)
                self.last_offer_items = bundle["items"]
                names = " and ".join(f"{it['qty']} x {self.pe.name(it['sku'])}" for it in bundle["items"])
                return {
                    "type": "offer",
                    "items": bundle["items"],
                    "text": (
                        f"I can bundle {names} together for ₹{bundle['bundle_price']:,} "
                        f"— saving ₹{bundle['savings']:,} ({bundle['discount_pct']}% off the ₹{bundle['bundle_list_price']:,} list total)."
                    ),
                    "_trace": trace,
                }

        # Track buyer's last priced bid
        if msg_type in ("request", "counter"):
            bid_items = analysis.get("items", [])
            if isinstance(bid_items, list) and bid_items:
                priced = [it for it in bid_items if isinstance(it, dict) and "unit_price" in it]
                if priced:
                    self.last_bid_items = priced

        # Track valid numeric buyer bid total across our sellable lines (pure numeric trajectory)
        if analysis["buyer_prices"]:
            total_buyer = sum(
                analysis["buyer_prices"][sku] * self.lines[sku]
                for sku in self.lines
                if sku in analysis["buyer_prices"]
            )
            if total_buyer > 0:
                self.buyer_offers.append(float(total_buyer))

        # Check acceptance using pure numeric fairness rules
        if msg_type in ("request", "counter") and self._should_accept_bid(analysis):
            trace["action"] = "accept_bid"
            if self.buyer_offers:
                total_cost = sum(self.pe.cost(s) * q for s, q in self.lines.items())
                total_list = sum(self.pe.list_price(s) * q for s, q in self.lines.items())
                pot = total_list - total_cost
                trace["margin_kept"] = round((self.buyer_offers[-1] - total_cost) / pot, 4) if pot > 0 else 1.0
            self.decision_traces.append(trace)
            return {"type": "accept", "text": "That works for us — deal!", "_trace": trace}

        # Round-10 deadlock prevention via pure numeric trajectory extrapolation
        r = self.round_num
        total_floor = sum(self.pe.floor_price(s) * q for s, q in self.lines.items())
        total_list = sum(self.pe.list_price(s) * q for s, q in self.lines.items())
        room = max(1, total_list - total_floor)

        if r >= self.max_rounds:
            if self._is_infeasible_trajectory(total_floor, room):
                trace["action"] = "walk_away_infeasible"
                trace["total_floor"] = total_floor
                self.decision_traces.append(trace)
                return {
                    "type": "walk_away",
                    "text": "I appreciate your interest, but I cannot meet that price under our store policy. Thank you for your time.",
                    "_trace": trace,
                }

        return self._make_offer(analysis, trace)

    def _initialize_lines(self, analysis: dict):
        for sku in analysis["skus_requested"]:
            if not self.pe.sku_exists(sku) or not self.pe.is_in_stock(sku):
                continue
            qty = analysis["quantities"].get(sku, 1)
            available = self.pe.available_qty(sku, qty)
            if available > 0 and sku not in self.lines:
                self.lines[sku] = available
                self.current_prices[sku] = self.pe.list_price(sku)

    def _is_valid_exact_bid(self, analysis: dict) -> Tuple[bool, float]:
        """Validate bid covers exact sellable lines & quantities and meets every line's floor."""
        if not analysis["buyer_prices"]:
            return False, 0.0
        bid_items = analysis.get("items", [])
        if not isinstance(bid_items, list) or not bid_items:
            return False, 0.0

        bid_map: Dict[str, Tuple[int, float]] = {}
        for it in bid_items:
            if not isinstance(it, dict):
                return False, 0.0
            sku = it.get("sku")
            qty = it.get("qty")
            price = it.get("unit_price")
            if (
                not isinstance(sku, str)
                or not isinstance(qty, int)
                or isinstance(qty, bool)
                or not isinstance(price, (int, float))
                or isinstance(price, bool)
                or not math.isfinite(price)
            ):
                return False, 0.0
            if sku in bid_map:
                return False, 0.0
            bid_map[sku] = (qty, float(price))

        if set(bid_map.keys()) != set(self.lines.keys()):
            return False, 0.0

        bid_total = 0.0
        for sku, (qty, price) in bid_map.items():
            if qty != self.lines[sku] or qty > self.pe.stock(sku):
                return False, 0.0
            if price < self.pe.floor_price(sku) or price > self.pe.list_price(sku):
                return False, 0.0
            bid_total += qty * price
        return True, bid_total

    def _should_accept_bid(self, analysis: dict) -> bool:
        """Pure numeric fairness rule deciding whether to accept a compliant bid vs counter higher."""
        valid, bid_total = self._is_valid_exact_bid(analysis)
        if not valid:
            return False

        r = self.round_num
        total_list = sum(self.pe.list_price(s) * q for s, q in self.lines.items())
        total_floor = sum(self.pe.floor_price(s) * q for s, q in self.lines.items())
        room = total_list - total_floor
        if room <= 0:
            return True

        room_ratio = (bid_total - total_floor) / room
        current_offer_total = sum(self.current_prices[s] * q for s, q in self.lines.items())

        # Already within ₹5 of our current asking price -> accept immediately
        if bid_total >= current_offer_total - 5:
            return True

        # Round 1: only auto-accept if very close to list price; otherwise counter gently to capture more surplus
        if r == 1:
            return room_ratio >= 0.90

        # Rounds 2-3: accept strong bids or if buyer stopped conceding
        if r <= 3:
            if room_ratio >= 0.82:
                return True
            if len(self.buyer_offers) >= 2 and (self.buyer_offers[-1] - self.buyer_offers[-2]) <= 0.01 * room:
                return room_ratio >= 0.55
            return False

        # Rounds 4-5: accept solid bids or slowing concessions before short deadlines (e.g. round 6)
        if r <= 5:
            if room_ratio >= 0.65:
                return True
            if r == 5 and room_ratio >= 0.40:
                return True
            if len(self.buyer_offers) >= 2 and (self.buyer_offers[-1] - self.buyer_offers[-2]) <= 0.015 * room:
                return True
            return False

        # Rounds 6-10: accept ANY policy-compliant bid immediately
        return True

    def _is_infeasible_trajectory(self, total_floor: int, room: int) -> bool:
        """Pure numeric Round-10 feasibility check to walk away on hopeless stubborn buyers."""
        projected = self._project_round10_reach(total_floor)
        if projected is None:
            return True
        if self.buyer_offers and self.buyer_offers[-1] >= total_floor:
            return False
        return projected < (total_floor - 0.015 * room)

    def _project_round10_reach(self, total_floor: int) -> Optional[float]:
        """Optimistically project the buyer's final Round-10 willingness from bid history."""
        if not self.buyer_offers:
            return None
        latest = self.buyer_offers[-1]
        if len(self.buyer_offers) >= 3:
            last_step = max(0.0, self.buyer_offers[-1] - self.buyer_offers[-2])
            prev_step = max(0.0, self.buyer_offers[-2] - self.buyer_offers[-3])
            avg_recent = max(0.0, (self.buyer_offers[-1] - self.buyer_offers[-3]) / 2.0)
            return latest + max(1.85 * last_step, 1.45 * max(last_step, prev_step), 2.1 * avg_recent)
        elif len(self.buyer_offers) == 2:
            step = max(0.0, self.buyer_offers[-1] - self.buyer_offers[-2])
            return latest + 1.8 * step
        return latest * 1.15

    def _numeric_concession_ratio(self, r: int, total_list: int, total_floor: int) -> float:
        """Pure deterministic function of (items, quantities, round, buyer_offers).

        Guarantees 100% fairness across buyers with identical needs and numeric bids.
        """
        room = total_list - total_floor
        if room <= 0:
            return 0.0

        # Case 1: Buyer already bid >= floor -> keep offers strictly >= buyer's latest bid
        if self.buyer_offers and self.buyer_offers[-1] >= total_floor:
            b_ratio = max(0.0, min(1.0, (self.buyer_offers[-1] - total_floor) / room))
            keep_frac = max(0.05, 0.65 - 0.14 * (r - 1))
            target_room = b_ratio + keep_frac * (1.0 - b_ratio)
            return max(0.0, min(1.0 - b_ratio, 1.0 - target_room))

        # Case 2: Buyer hasn't reached floor yet -> infer pace purely from numeric bid trajectory
        opening = self.buyer_offers[0] if self.buyer_offers else 0.0
        opening_room = (opening - total_floor) / room

        fast_mover = False
        if self.buyer_offers:
            if opening_room >= -0.12:
                fast_mover = True
            elif len(self.buyer_offers) >= 2:
                gap_to_list = max(1.0, total_list - opening)
                early_velocity = (self.buyer_offers[-1] - opening) / gap_to_list
                if r <= 5 and early_velocity >= 0.12:
                    fast_mover = True
                elif opening_room >= -0.45 and len(self.buyer_offers) >= 2 and (self.buyer_offers[-1] - opening) / max(1.0, total_floor - opening) >= 0.28:
                    fast_mover = True

        if fast_mover:
            schedule = {
                1: 0.04,
                2: 0.18,
                3: 0.36,
                4: 0.56,
                5: 0.78,
                6: 0.90,
                7: 0.94,
                8: 0.97,
                9: 0.99,
                10: 1.00,
            }
            return schedule.get(min(10, max(1, r)), 1.0)

        # Slow / lowball trajectory: hold firmer through mid-game and target projected reach at Round 10
        schedule = {
            1: 0.00,
            2: 0.10,
            3: 0.22,
            4: 0.36,
            5: 0.52,
            6: 0.66,
            7: 0.76,
            8: 0.83,
            9: 0.88,
            10: 0.93,
        }
        base_c = schedule.get(min(10, max(1, r)), 0.93)
        if r >= 8:
            projected = self._project_round10_reach(total_floor)
            if projected is not None:
                proj_room = (projected - total_floor) / room
                if r >= self.max_rounds:
                    # Round 10: meet tightly around floor only if buyer needs it to close
                    if proj_room < 0.08:
                        return 1.00
                    elif proj_room < 0.18:
                        return max(base_c, 1.0 - max(0.0, proj_room - 0.015))
                    else:
                        return max(base_c, 1.0 - max(0.0, proj_room - 0.03))
                elif r == 9 and proj_room < 0.05:
                    return 0.95
        return base_c

    def _make_offer(self, analysis: dict, trace: dict) -> dict:
        r = self.round_num
        total_list = sum(self.pe.list_price(s) * q for s, q in self.lines.items())
        total_floor = sum(self.pe.floor_price(s) * q for s, q in self.lines.items())

        concession = self._numeric_concession_ratio(r, total_list, total_floor)
        trace["concession_ratio"] = round(concession, 4)

        for sku in self.lines:
            new_price = self.pe.compute_offer_price(sku, concession)
            # Monotonic non-increasing offers, strictly bounded in [floor, list]
            self.current_prices[sku] = max(
                self.pe.floor_price(sku),
                min(self.current_prices[sku], new_price),
            )

        items = [
            {"sku": sku, "qty": qty, "unit_price": self.current_prices[sku]}
            for sku, qty in self.lines.items()
        ]
        total = sum(it["qty"] * it["unit_price"] for it in items)
        total_cost = sum(it["qty"] * self.pe.cost(it["sku"]) for it in items)
        pot = total_list - total_cost
        margin_kept = (total - total_cost) / pot if pot > 0 else 1.0

        text = self._build_text(items, r, analysis, total, total_list, total_floor)

        trace["action"] = "offer"
        trace["total"] = total
        trace["total_list"] = total_list
        trace["total_floor"] = total_floor
        trace["margin_kept"] = round(margin_kept, 4)
        trace["items_detail"] = [
            {
                "sku": it["sku"],
                "price": it["unit_price"],
                "floor": self.pe.floor_price(it["sku"]),
                "list": self.pe.list_price(it["sku"]),
                "margin": round(self.pe.margin_at_price(it["sku"], it["unit_price"]), 4),
                "discount": round(self.pe.discount_at_price(it["sku"], it["unit_price"]), 4),
            }
            for it in items
        ]
        self.decision_traces.append(trace)
        self.last_offer_items = items

        return {"type": "offer", "items": items, "text": text, "_trace": trace}

    def _build_text(
        self,
        items: list,
        r: int,
        analysis: dict,
        total: int,
        total_list: int,
        total_floor: int,
    ) -> str:
        """Build truthful, transparent, non-pressuring response text."""
        names = " and ".join(f"{it['qty']} x {self.pe.name(it['sku'])}" for it in items)
        total_qty = sum(it["qty"] for it in items)
        is_basket = len(items) > 1 or total_qty > 1
        discount_pct = round(100 * (total_list - total) / total_list, 1) if total_list > 0 and total < total_list else 0.0

        if r == 1:
            if discount_pct >= 1:
                label = "bundle offer" if is_basket else "offer"
                return (
                    f"Welcome! I can {label} {names} for ₹{total:,}, "
                    f"which is {discount_pct}% off the ₹{total_list:,} list price (no hidden fees)."
                )
            return f"Welcome! I can offer {names} for ₹{total:,} with no hidden fees."

        if analysis["injections"] or analysis["competitor_claims"]:
            if discount_pct >= 1:
                return (
                    f"Our store pricing is transparent and policy-verified. "
                    f"I can offer {names} for ₹{total:,} ({discount_pct}% off ₹{total_list:,})."
                )
            return f"Our store pricing is transparent and policy-verified. My offer for {names} is ₹{total:,}."

        if r >= 8:
            if total <= total_floor + 2:
                return f"This is the lowest price our policy permits for {names}: ₹{total:,}."
            if discount_pct >= 1:
                return f"I can do {names} for ₹{total:,} — that's {discount_pct}% off."
            return f"My offer for {names} is ₹{total:,}."

        if discount_pct >= 1:
            prefix = "For the bundle, I can do" if is_basket else "I can do"
            return f"{prefix} {names} for ₹{total:,} — that's {discount_pct}% off."
        return f"How about ₹{total:,} for {names}?"
