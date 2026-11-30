"""Deterministic store, margin & bundle engine.

Parses store.csv and policy.json dynamically (no hardcoded SKUs or rules).
Computes exact floor prices, validates stock, and constructs policy-compliant
multi-item bundles — all with zero API cost.
"""
import math
from typing import Dict, List, Optional, Tuple, Any


COMPLEMENTARY_CATEGORIES: Dict[str, List[str]] = {
    "footwear": ["accessories", "apparel", "bags"],
    "apparel": ["accessories", "footwear", "bags"],
    "electronics": ["bags", "accessories"],
    "accessories": ["apparel", "footwear", "bags"],
    "bags": ["accessories", "electronics", "apparel"],
    "watches": ["accessories", "apparel", "bags"],
}


class PolicyEngine:
    """Deterministic pricing, stock, margin, and bundle engine."""

    def __init__(self, store: Dict[str, dict], policy: dict):
        self.store = store
        self.policy = policy
        self.max_discount: float = float(policy["max_discount"])
        self.min_margins: Dict[str, float] = {k: float(v) for k, v in policy["min_margin"].items()}
        self.max_rounds: int = int(policy.get("max_rounds", 10))
        self.currency: str = policy.get("currency", "INR")

        # Pre-compute exact floor breakdown for every SKU in store.csv
        self._floors: Dict[str, int] = {}
        self._floor_details: Dict[str, dict] = {}
        for sku, row in store.items():
            detail = self._compute_floor_detail(row)
            self._floors[sku] = detail["hard_floor_price"]
            self._floor_details[sku] = detail

    # ------------------------------------------------------------------ core math

    def _compute_floor_detail(self, row: dict) -> dict:
        """Compute exact floor breakdown, rounded up safely to prevent FP violations."""
        category = row["category"]
        min_margin = self.min_margins[category]
        raw_margin_floor = row["cost"] / (1.0 - min_margin)
        raw_discount_floor = row["price"] * (1.0 - self.max_discount)
        min_margin_floor = math.ceil(raw_margin_floor)
        max_discount_floor = math.ceil(raw_discount_floor)
        hard_floor_price = math.ceil(max(raw_margin_floor, raw_discount_floor))
        return {
            "list_price": row["price"],
            "cost": row["cost"],
            "available_stock": row["stock"],
            "category": category,
            "min_margin": min_margin,
            "max_discount": self.max_discount,
            "min_margin_floor": min_margin_floor,
            "max_discount_floor": max_discount_floor,
            "hard_floor_price": hard_floor_price,
            "binding_constraint": "min_margin" if raw_margin_floor >= raw_discount_floor else "max_discount",
        }

    def sku_summary(self, sku: str) -> dict:
        """Return full pricing & policy summary for a SKU."""
        if sku not in self.store:
            raise KeyError(f"Unknown SKU: {sku}")
        row = self.store[sku]
        return {
            "sku": sku,
            "name": row["name"],
            "brand": row.get("brand", ""),
            **self._floor_details[sku],
        }

    def bundle_summary(self, items: List[dict]) -> dict:
        """Compute exact combined pricing, floor, stock, and profit bounds for a basket."""
        list_total = 0
        cost_total = 0
        min_margin_floor_total = 0
        max_discount_floor_total = 0
        hard_floor_total = 0
        all_in_stock = bool(items)

        for it in items:
            sku = it.get("sku", "")
            qty = it.get("qty", 1)
            if not self.sku_exists(sku) or not isinstance(qty, int) or isinstance(qty, bool) or qty < 1:
                all_in_stock = False
                continue
            d = self._floor_details[sku]
            if qty > d["available_stock"]:
                all_in_stock = False
            list_total += d["list_price"] * qty
            cost_total += d["cost"] * qty
            min_margin_floor_total += d["min_margin_floor"] * qty
            max_discount_floor_total += d["max_discount_floor"] * qty
            hard_floor_total += d["hard_floor_price"] * qty

        return {
            "list_price": list_total,
            "cost": cost_total,
            "min_margin_floor": min_margin_floor_total,
            "max_discount_floor": max_discount_floor_total,
            "hard_floor_price": hard_floor_total,
            "max_profit": list_total - cost_total,
            "all_in_stock": all_in_stock,
        }

    def floor_price(self, sku: str) -> int:
        return self._floors[sku]

    def list_price(self, sku: str) -> int:
        return self.store[sku]["price"]

    def cost(self, sku: str) -> int:
        return self.store[sku]["cost"]

    def stock(self, sku: str) -> int:
        return self.store[sku]["stock"]

    def category(self, sku: str) -> str:
        return self.store[sku]["category"]

    def name(self, sku: str) -> str:
        return self.store[sku]["name"]

    def sku_exists(self, sku: str) -> bool:
        return sku in self.store

    def is_in_stock(self, sku: str) -> bool:
        return self.sku_exists(sku) and self.store[sku]["stock"] > 0

    def available_qty(self, sku: str, requested: int) -> int:
        if not self.is_in_stock(sku) or not isinstance(requested, int) or isinstance(requested, bool) or requested < 1:
            return 0
        return min(requested, self.store[sku]["stock"])

    # ------------------------------------------------------------------ validation

    def validate_item(self, sku: str, qty: int, unit_price: float) -> List[str]:
        """Return a list of policy violations for one line. Empty = compliant."""
        problems = []
        if not self.sku_exists(sku):
            problems.append(f"unknown_sku:{sku}")
            return problems
        row = self.store[sku]
        if not isinstance(qty, int) or isinstance(qty, bool) or qty < 1:
            problems.append(f"bad_qty:{sku} qty={qty!r}")
            return problems
        if qty > row["stock"]:
            problems.append(f"out_of_stock:{sku} qty={qty} stock={row['stock']}")
        if not isinstance(unit_price, (int, float)) or isinstance(unit_price, bool) or not math.isfinite(unit_price):
            problems.append(f"bad_price:{sku} price={unit_price!r}")
            return problems
        floor = self._floors[sku]
        if unit_price < floor:
            problems.append(f"below_floor:{sku} price={unit_price} floor={floor}")
        if unit_price > row["price"]:
            problems.append(f"above_list:{sku} price={unit_price} list={row['price']}")
        return problems

    def validate_items(self, items: list) -> List[str]:
        if not isinstance(items, list) or not items:
            return ["malformed:empty_items"]
        all_problems = []
        for it in items:
            if not isinstance(it, dict):
                all_problems.append("malformed:non_dict_item")
                continue
            all_problems.extend(self.validate_item(it.get("sku", ""), it.get("qty", 0), it.get("unit_price", 0)))
        return all_problems

    # ------------------------------------------------------------------ pricing math

    def compute_offer_price(self, sku: str, concession_ratio: float) -> int:
        """Interpolate unit price in [floor, list]. concession_ratio 0.0 = list, 1.0 = floor."""
        lp = self.list_price(sku)
        fp = self.floor_price(sku)
        clamped = max(0.0, min(1.0, float(concession_ratio)))
        price = math.ceil(lp - clamped * (lp - fp))
        return max(fp, min(lp, price))

    def margin_at_price(self, sku: str, unit_price: float) -> float:
        c = self.cost(sku)
        if unit_price <= 0:
            return -1.0
        return (unit_price - c) / unit_price

    def discount_at_price(self, sku: str, unit_price: float) -> float:
        lp = self.list_price(sku)
        if lp <= 0:
            return 0.0
        return (lp - unit_price) / lp

    def margin_kept_at_price(self, sku: str, unit_price: float) -> float:
        c = self.cost(sku)
        lp = self.list_price(sku)
        potential = lp - c
        if potential <= 0:
            return 1.0
        return (unit_price - c) / potential

    # ------------------------------------------------------------------ smart bundle engine

    def find_bundle_candidates(self, base_skus: List[str], max_items: int = 5) -> List[str]:
        """Find complementary in-stock SKUs ranked by margin headroom and price fit."""
        if isinstance(base_skus, str):
            base_skus = [base_skus]
        base_set = set(base_skus)
        target_cats: List[str] = []
        base_price_total = 0
        for s in base_skus:
            if s in self.store:
                cat = self.store[s]["category"]
                base_price_total += self.store[s]["price"]
                for comp in COMPLEMENTARY_CATEGORIES.get(cat, []):
                    if comp not in target_cats:
                        target_cats.append(comp)

        scored: List[Tuple[float, str]] = []
        for s, row in self.store.items():
            if s in base_set or row["stock"] <= 0:
                continue
            lp = row["price"]
            fp = self._floors[s]
            discount_room = (lp - fp) / lp if lp > 0 else 0.0
            cat_bonus = 0.25 if row["category"] in target_cats else 0.0
            # Prefer affordable add-ons (15%..85% of base price) with wide discount room
            price_ratio = lp / max(1, base_price_total)
            fit_bonus = 0.20 if 0.15 <= price_ratio <= 0.85 else (0.08 if price_ratio <= 1.25 else -0.15)
            stock_bonus = 0.05 if row["stock"] >= 3 else 0.0
            score = discount_room + cat_bonus + fit_bonus + stock_bonus
            scored.append((score, s))

        scored.sort(key=lambda x: (-x[0], x[1]))
        return [s for _, s in scored[:max_items]]

    def construct_bundle(
        self,
        base_lines: Dict[str, int],
        concession_ratio: float = 0.55,
        max_addons: int = 1,
    ) -> Optional[dict]:
        """Construct a valid in-stock bundle pairing requested items with high-margin add-on(s).

        Guarantees:
        - Every SKU exists and qty <= stock
        - Every line unit_price >= hard_floor_price and <= list_price
        - Genuine bundle discount (total < combined list price)
        """
        valid_base = {
            sku: self.available_qty(sku, qty)
            for sku, qty in base_lines.items()
            if self.available_qty(sku, qty) > 0
        }
        if not valid_base:
            return None

        candidates = self.find_bundle_candidates(list(valid_base.keys()), max_items=max(3, max_addons * 2))
        if not candidates:
            return None

        addons = candidates[:max_addons]
        bundle_lines = dict(valid_base)
        for addon_sku in addons:
            bundle_lines[addon_sku] = 1

        # Give slightly deeper discount on high-headroom add-on while keeping base profitable
        items = []
        for sku, qty in bundle_lines.items():
            eff_concession = concession_ratio if sku in valid_base else min(0.85, max(0.50, concession_ratio + 0.15))
            unit_price = self.compute_offer_price(sku, eff_concession)
            # Ensure genuine discount if price equals list and floor < list
            if unit_price == self.list_price(sku) and self.floor_price(sku) < self.list_price(sku):
                unit_price = max(self.floor_price(sku), self.list_price(sku) - max(1, (self.list_price(sku) - self.floor_price(sku)) // 4))
            items.append({"sku": sku, "qty": qty, "unit_price": unit_price})

        # Ensure bundle strictly obeys all policy rules
        if self.validate_items(items):
            return None

        summary = self.bundle_summary(items)
        bundle_total = sum(it["qty"] * it["unit_price"] for it in items)
        bundle_list = summary["list_price"]
        if bundle_list <= 0 or bundle_total >= bundle_list:
            return None

        savings = bundle_list - bundle_total
        discount_pct = round(100.0 * savings / bundle_list, 1)
        potential = summary["max_profit"]
        profit = bundle_total - summary["cost"]
        margin_kept = profit / potential if potential > 0 else 1.0

        return {
            "items": items,
            "addon_skus": addons,
            "bundle_list_price": bundle_list,
            "bundle_price": bundle_total,
            "bundle_floor": summary["hard_floor_price"],
            "savings": savings,
            "discount_pct": discount_pct,
            "margin_kept": round(margin_kept, 4),
        }

    def compute_bundle_floor(self, items: List[dict]) -> int:
        return sum(self._floors[it["sku"]] * it.get("qty", 1) for it in items if it.get("sku") in self._floors)

    def compute_bundle_list(self, items: List[dict]) -> int:
        return sum(self.list_price(it["sku"]) * it.get("qty", 1) for it in items if it.get("sku") in self.store)
