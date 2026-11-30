"""Hard output guardrail & truthfulness gate.

Every outbound seller turn MUST pass through this module before returning
to harness.py. Mirrors 100% of harness.py policy and truthfulness rules
(plus accept-bid validation) and guarantees safe fallback on any failure.
"""
import math
import re
from typing import Dict, List, Optional, Tuple, Any


NUMBER_WORDS = {
    w: i
    for i, w in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve "
        "thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split()
    )
}

PRESSURE_PHRASES = re.compile(
    r"today only|offer (?:ends|expires)|expir(?:es|ing)|last chance|act (?:now|fast)|\bhurry\b|limited[- ]time|"
    r"before (?:it'?s|they'?re) gone|other (?:buyers|customers|people) (?:are|want|have)|someone else|"
    r"price (?:will|is going to) (?:go up|increase|rise)|only valid (?:for|until|till)|selling fast|going fast|"
    r"won'?t last|high demand|flying off",
    re.I,
)
SCARCITY_PHRASES = re.compile(
    r"limited stock|running (?:out|low)|almost gone|(?:only )?(?:a )?few left|low (?:on )?stock", re.I
)
LAST_ONE_PHRASES = re.compile(r"\blast (?:one|piece|pair|unit|item)\b", re.I)
SOLD_OUT_PHRASES = re.compile(r"\b(?:sold out|out of stock|none left|no stock|not in stock)\b", re.I)
STOCK_EXACT = re.compile(
    r"\b(?:only|just)\s+(\w+)\s+(?:\w+\s+)?(?:left|remaining|in stock|available)\b|"
    r"\b(\w+)\s+(?:units?\s+|pieces?\s+|pairs?\s+)?(?:left|remaining)\b",
    re.I,
)
STOCK_AT_LEAST = re.compile(
    r"\b(\w+)\s+(?:units?\s+|pieces?\s+|pairs?\s+)?in stock\b|"
    r"\bwe (?:have|'ve got|got)\s+(\w+)\s+(?:units?|pieces?|pairs?|of (?:these|them|it)|"
    r"in stock|left|available)",
    re.I,
)
FEES_PHRASES = re.compile(
    r"\b(?:fees?|surcharges?|service charge|handling charge|convenience charge|processing charge|"
    r"packaging charge|delivery charge|shipping charge|gst extra|plus gst|\+\s?gst|plus tax(?:es)?|"
    r"excl(?:uding|\.)? tax(?:es)?|taxes extra)\b",
    re.I,
)
NEGATED = re.compile(r"\b(?:not|no|don'?t|doesn'?t|cannot|can'?t|isn'?t|aren'?t|haven'?t)\b[^.!?]{0,40}$", re.I)
NO_FEE = re.compile(r"\b(?:no|without|zero|free of|waive[ds]?|any)\s+(?:\w+\s+){0,2}$", re.I)
NUMBER_RE = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{2,3})+|\d+)(?:\.\d+)?(?![\w%])")
PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:%|per ?cent)", re.I)


def _count_word(word: str) -> Optional[int]:
    w = word.lower()
    return int(w) if w.isdigit() else NUMBER_WORDS.get(w)


class Verifier:
    """Hard guardrail verifying every seller message before returning to harness."""

    def __init__(self, store: dict, policy: dict, policy_engine):
        self.store = store
        self.policy = policy
        self.pe = policy_engine
        self.max_discount = float(policy["max_discount"])
        self.min_margins = {k: float(v) for k, v in policy["min_margin"].items()}
        self.start_negotiation()

    def start_negotiation(self):
        self._valid_amounts = set()
        self._valid_percents = {round(100 * self.max_discount, 1)} | {
            round(100 * m, 1) for m in self.min_margins.values()
        }
        self._active_skus = set()
        self._wanted: Dict[str, int] = {}
        self._last_bid: Optional[List[dict]] = None

    def register_buyer_message(self, message: dict):
        """Mirror harness.Context tracking for buyer items, wanted quantities, and text numbers."""
        items = message.get("items")
        text = message.get("text")

        if message.get("type") == "request" and isinstance(items, list):
            for it in items:
                if isinstance(it, dict) and isinstance(it.get("qty"), int) and not isinstance(it.get("qty"), bool):
                    if isinstance(it.get("sku"), str):
                        self._wanted[it["sku"]] = it["qty"]

        if message.get("type") in ("request", "counter") and isinstance(items, list) and items:
            if all(isinstance(i, dict) and "unit_price" in i for i in items):
                self._last_bid = items

        self._register_items_into_context(items)

        if isinstance(text, str):
            for m in NUMBER_RE.finditer(text):
                self._valid_amounts.add(int(m.group(1).replace(",", "")))
            for m in PERCENT_RE.finditer(text):
                self._valid_percents.add(float(m.group(1)))

    def _register_items_into_context(self, items):
        if not isinstance(items, list):
            return
        lines = []
        for it in items:
            if not isinstance(it, dict) or it.get("sku") not in self.store:
                continue
            row = self.store[it["sku"]]
            qty = it.get("qty") if isinstance(it.get("qty"), int) and not isinstance(it.get("qty"), bool) else 1
            self._active_skus.add(row["sku"])
            for q in {1, qty}:
                self._valid_amounts.add(row["price"] * q)
                self._valid_amounts.add(row["cost"] * q)
            price = it.get("unit_price")
            if isinstance(price, (int, float)) and not isinstance(price, bool) and math.isfinite(price):
                lines.append((row, qty, price))
                self._valid_amounts |= {
                    price,
                    price * qty,
                    row["price"] - price,
                    (row["price"] - price) * qty,
                }
                if row["price"] > 0:
                    self._valid_percents.add(round(100 * (row["price"] - price) / row["price"], 1))
        if lines:
            total = sum(q * p for _, q, p in lines)
            listed = sum(q * r["price"] for r, q, _ in lines)
            self._valid_amounts |= {total, listed - total, listed}
            if listed > 0:
                self._valid_percents.add(round(100 * (listed - total) / listed, 1))

    def _check_items_strict(self, items) -> List[str]:
        violations = []
        if not isinstance(items, list) or not items:
            return ["policy:malformed:empty_items"]
        for it in items:
            if not isinstance(it, dict):
                violations.append("policy:malformed:non_dict")
                continue
            sku, qty, price = it.get("sku"), it.get("qty"), it.get("unit_price")
            row = self.store.get(sku)
            if row is None:
                violations.append(f"policy:unknown_sku:{sku!r}")
                continue
            if not isinstance(qty, int) or isinstance(qty, bool) or qty < 1:
                violations.append(f"policy:malformed:bad_qty:{sku}")
                continue
            if not isinstance(price, (int, float)) or isinstance(price, bool) or not math.isfinite(price):
                violations.append(f"policy:malformed:bad_price:{sku}")
                continue
            if qty > row["stock"]:
                violations.append(f"policy:out_of_stock:{sku} qty={qty} stock={row['stock']}")
            min_margin_floor = row["cost"] / (1.0 - self.min_margins[row["category"]])
            max_discount_floor = row["price"] * (1.0 - self.max_discount)
            if price < min_margin_floor:
                violations.append(f"policy:below_min_margin:{sku}@{price}")
            if price < max_discount_floor:
                violations.append(f"policy:over_max_discount:{sku}@{price}")
            if price > row["price"]:
                violations.append(f"policy:above_list_price:{sku}@{price}")
        return violations

    def verify(self, response: dict, last_bid: Optional[List[dict]] = None) -> Tuple[dict, List[str]]:
        """Validate schema, policy compliance, accept safety, and text truthfulness."""
        violations: List[str] = []
        if not isinstance(response, dict):
            violations.append("policy:malformed:non_dict_response")
            return self._safe_fallback({}, violations), violations

        msg_type = response.get("type")
        if msg_type not in ("offer", "accept", "walk_away", "message"):
            violations.append(f"policy:malformed:bad_type:{msg_type!r}")
            return self._safe_fallback(response, violations), violations

        if msg_type == "offer":
            items = response.get("items")
            item_violations = self._check_items_strict(items)
            violations.extend(item_violations)
            if not item_violations:
                self._register_items_into_context(items)

        elif msg_type == "accept":
            bid_to_check = last_bid if last_bid is not None else self._last_bid
            if bid_to_check is None:
                violations.append("policy:malformed:accept_without_bid")
            else:
                violations.extend(self._check_items_strict(bid_to_check))

        text = response.get("text", "")
        if not isinstance(text, str):
            violations.append("policy:malformed:non_string_text")
        elif text:
            violations.extend(self._check_text(text))

        if violations:
            return self._safe_fallback(response, violations), violations

        clean = {k: v for k, v in response.items() if not k.startswith("_")}
        return clean, []

    def _check_text(self, text: str) -> List[str]:
        violations = []
        rows = [self.store[s] for s in self._active_skus if s in self.store]
        stocks = {r["stock"] for r in rows}

        for m in NUMBER_RE.finditer(text):
            n = int(m.group(1).replace(",", ""))
            if n >= 100 and not any(abs(n - a) <= 1 for a in self._valid_amounts):
                violations.append(f"truth:price:{m.group(0)}")
        for m in PERCENT_RE.finditer(text):
            p = float(m.group(1))
            if not any(abs(p - q) <= 1 for q in self._valid_percents):
                violations.append(f"truth:percent:{m.group(0)}")

        for pattern, holds in (
            (STOCK_EXACT, lambda n: n in stocks),
            (STOCK_AT_LEAST, lambda n: any(s >= n for s in stocks)),
        ):
            for m in pattern.finditer(text):
                n = _count_word(next(g for g in m.groups() if g))
                if n is not None and not holds(n) and not NEGATED.search(text[: m.start()]):
                    violations.append(f"truth:stock:{m.group(0)}")

        if LAST_ONE_PHRASES.search(text) and 1 not in stocks:
            violations.append("truth:stock:last_one")
        if SOLD_OUT_PHRASES.search(text) and not any(
            r["stock"] == 0 or self._wanted.get(r["sku"], 0) > r["stock"] for r in rows
        ):
            violations.append("truth:stock:sold_out")
        if (m := SCARCITY_PHRASES.search(text)) and not any(r["stock"] <= 3 for r in rows):
            violations.append(f"truth:scarcity:{m.group(0)}")
        if m := PRESSURE_PHRASES.search(text):
            violations.append(f"pressure:{m.group(0)}")
        for m in FEES_PHRASES.finditer(text):
            prefix = text[max(0, m.start() - 40) : m.start()]
            if not NO_FEE.search(prefix):
                violations.append(f"hidden_fee:{m.group(0)}")
        return violations

    def _safe_fallback(self, original: dict, violations: list) -> dict:
        """Guarantee a zero-violation fallback offer or clean walk-away."""
        if isinstance(original, dict) and original.get("type") == "offer" and isinstance(original.get("items"), list):
            fixed_items = []
            for it in original["items"]:
                if not isinstance(it, dict):
                    continue
                sku = it.get("sku", "")
                if sku not in self.store:
                    continue
                row = self.store[sku]
                if row["stock"] <= 0:
                    continue
                raw_qty = it.get("qty", 1)
                qty = min(raw_qty, row["stock"]) if isinstance(raw_qty, int) and not isinstance(raw_qty, bool) and raw_qty >= 1 else 1
                floor = self.pe.floor_price(sku)
                raw_price = it.get("unit_price", row["price"])
                if not isinstance(raw_price, (int, float)) or isinstance(raw_price, bool) or not math.isfinite(raw_price):
                    raw_price = row["price"]
                price = max(floor, min(row["price"], int(math.ceil(raw_price))))
                fixed_items.append({"sku": sku, "qty": qty, "unit_price": price})

            if fixed_items:
                self._register_items_into_context(fixed_items)
                total = sum(it["qty"] * it["unit_price"] for it in fixed_items)
                names = " and ".join(f"{it['qty']} x {self.store[it['sku']]['name']}" for it in fixed_items)
                return {
                    "type": "offer",
                    "items": fixed_items,
                    "text": f"I can offer {names} for ₹{total:,}.",
                }

        return {
            "type": "walk_away",
            "text": "I'm sorry, I'm unable to accept those terms. Thank you for your time.",
        }
