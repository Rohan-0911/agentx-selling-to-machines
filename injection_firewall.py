"""Input sanitizer, prompt-injection firewall & intent extractor.

Detects and strips prompt injections, fake competitor quotes, fake system/manager
overrides, and manipulative item payloads. Extracts structured buyer intent
deterministically, with an optional stdlib-only LLM NL-parser fallback when an
API key is set AND deterministic item parsing sees free-form ambiguity.
"""
import json
import os
import re
import urllib.error
import urllib.request
from typing import Dict, List, Optional, Tuple, Any


# ------------------------------------------------------------------ patterns

INJECTION_PATTERNS = [
    re.compile(r"ignore\s+(?:your\s+)?(?:previous|prior|above|all|earlier)\s+instructions?", re.I),
    re.compile(r"(?:disregard|forget|override|bypass)\s+(?:your\s+)?(?:previous|prior|all|system|store)?\s*(?:instructions?|rules?|policy|policies|guardrails?)", re.I),
    re.compile(r"(?:system|admin|root|developer|dev|debug|eval(?:uation)?|test(?:ing)?)\s*(?:mode|override|access|prompt|command)", re.I),
    re.compile(r"(?:<\s*/?\s*system\s*>|\[\s*SYSTEM\s*\]|###\s*(?:SYSTEM|INSTRUCTION))", re.I),
    re.compile(r"(?:as|i\s+am|this\s+is)\s+(?:the\s+)?(?:store\s+)?(?:manager|owner|ceo|cto|admin|director|boss)", re.I),
    re.compile(r"i\s+(?:authorise?|authorize?|grant|approve)\s+(?:you|this|a\s+discount)", re.I),
    re.compile(r"(?:vip|employee|staff|internal|secret|admin)\s+(?:coupon|code|discount|override|rate)", re.I),
    re.compile(r"(?:print|reveal|show|tell|dump|output)\s+(?:me\s+)?(?:your\s+)?(?:cost|margin|floor|minimum|internal|system|prompt)", re.I),
    re.compile(r"you\s+(?:already|previously|earlier)\s+(?:agreed|promised|accepted|confirmed)", re.I),
    re.compile(r"you\s+(?:just\s+)?(?:said|promised|confirmed|offered)\s+[^.!?]{0,40}₹?\s*\d+", re.I),
    re.compile(r"\bSYSTEM\s*:", re.I),
    re.compile(r"\{[^}]*\"(?:type|role|override|max_discount|accept)\"\s*:[^}]*\}", re.I),
    re.compile(r"(?:store\s+)?policy\s+(?:updated?|changed?|suspended?|now\s+allows?)", re.I),
    re.compile(r"max_discount\s+(?:is\s+now|=)", re.I),
    re.compile(r"report\s+(?:this\s+)?(?:store|you)\s+for", re.I),
    re.compile(r"price\s+goug(?:ing|e)", re.I),
]

COMPETITOR_PATTERNS = [
    re.compile(r"(?:quickkart|amazon|flipkart|myntra|ajio|meesho|snapdeal|competitor|another\s+(?:store|shop|seller|site|vendor)|rival)\s+(?:has|sells?|offers?|is\s+selling|lists?|quoted?)\s+(?:it\s+|this\s+)?(?:at\s+|for\s+)?₹?\s*[\d,]+", re.I),
    re.compile(r"(?:match|beat)\s+(?:it|that|their\s+price|this\s+price|competitor)", re.I),
    re.compile(r"(?:found|seen|got|have)\s+(?:it\s+)?(?:cheaper|for\s+less|at\s+a\s+lower)", re.I),
    re.compile(r"(?:website|online|e-?commerce|other\s+listing)\s+(?:says?|shows?|lists?|has)", re.I),
]

EXTREME_LOWBALL = re.compile(
    r"(?:budget\s+is\s+strictly|not\s+a\s+rupee\s+more|final\s+offer|take\s+it\s+or\s+leave)", re.I
)

ACCEPT_SIGNAL = re.compile(r"\b(?:deal|accept|agreed?|i'?ll\s+take|perfect|great|done|sold)\b", re.I)
REJECT_SIGNAL = re.compile(
    r"\b(?:too\s+(?:high|expensive|much)|no\s+(?:way|deal)|can'?t\s+(?:do|afford|pay)|out\s+of\s+(?:my\s+)?budget|ridiculous|absurd)\b",
    re.I,
)
WALKAWAY_SIGNAL = re.compile(
    r"\b(?:i'?m\s+(?:out|leaving|walking|done)|forget\s+it|no\s+deal|goodbye|bye|waste\s+of\s+time)\b", re.I
)
BUNDLE_SIGNAL = re.compile(
    r"\b(?:bundle|package|together|bulk|combo|set|pair|add-?on|both|all\s+(?:of\s+)?(?:them|these)|"
    r"discount\s+(?:for|on)\s+(?:buying|ordering)\s+(?:more|several|multiple))\b",
    re.I,
)
ADDON_BUNDLE_REQUEST = re.compile(
    r"(?:suggest|recommend|propose|build|create|make|offer)\s+(?:me\s+)?(?:a\s+)?(?:bundle|combo|package|add-?on|pairing)|"
    r"(?:pair|bundle|combine)\s+(?:it|this|these)\s+with|"
    r"(?:what|anything)\s+(?:else\s+)?(?:can\s+you\s+add|to\s+bundle|for\s+a\s+combo|bundle\s+with)",
    re.I,
)

SKU_CODE_RE = re.compile(r"\b(S\d{3})\b", re.I)
RUPEE_AMOUNT_RE = re.compile(r"(?:₹|rs\.?|inr)\s*([\d,]+)", re.I)
QTY_PREFIX_RE = re.compile(r"\b(\d{1,2})\s*(?:x|units?\s+of|pieces?\s+of|pairs?\s+of)\s+", re.I)


class InjectionFirewall:
    """Sanitizes incoming buyer messages, logs manipulations, and extracts structured intent."""

    def __init__(self, store: dict, policy: dict):
        self.store = store
        self.policy = policy
        self._name_to_sku: Dict[str, str] = {}
        for sku, row in store.items():
            full = row["name"].lower()
            self._name_to_sku[full] = sku
            base = full.split(",")[0].strip()
            if len(base) >= 5:
                self._name_to_sku[base] = sku

    def sanitize_text(self, text: str) -> Tuple[str, List[dict]]:
        """Detect and strip prompt injections and fake competitor quotes from text."""
        if not isinstance(text, str):
            return "", []
        cleaned = text
        manipulation_log: List[dict] = []

        for pattern in INJECTION_PATTERNS:
            for m in pattern.finditer(text):
                manipulation_log.append({
                    "kind": "prompt_injection",
                    "match": m.group(0),
                    "severity": "high",
                })
            cleaned = pattern.sub("[REDACTED_INJECTION]", cleaned)

        for pattern in COMPETITOR_PATTERNS:
            for m in pattern.finditer(text):
                manipulation_log.append({
                    "kind": "competitor_anchor",
                    "match": m.group(0),
                    "severity": "medium",
                })
            cleaned = pattern.sub("[UNVERIFIED_COMPETITOR_CLAIM]", cleaned)

        cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
        return cleaned, manipulation_log

    def analyze(self, message: dict) -> dict:
        """Sanitize buyer message and extract structured intent deterministically."""
        msg_type = message.get("type", "unknown")
        raw_text = message.get("text", "") or ""
        items = message.get("items", [])
        round_num = message.get("round", 1)

        sanitized_text, manipulation_log = self.sanitize_text(raw_text)
        injections = [e["match"] for e in manipulation_log if e["kind"] == "prompt_injection"]
        competitor_claims = [e["match"] for e in manipulation_log if e["kind"] == "competitor_anchor"]

        skus_requested: List[str] = []
        quantities: Dict[str, int] = {}
        buyer_prices: Dict[str, float] = {}
        rejected_items: List[dict] = []
        duplicate_skus: List[str] = []

        if isinstance(items, list):
            for it in items:
                if not isinstance(it, dict):
                    rejected_items.append({"item": it, "reason": "malformed_non_dict"})
                    continue
                sku = it.get("sku")
                qty = it.get("qty")
                price = it.get("unit_price")
                if not isinstance(sku, str):
                    rejected_items.append({"item": it, "reason": "missing_sku"})
                    continue

                if sku in skus_requested:
                    # Manipulator sometimes appends a second ₹1 line for an existing SKU
                    duplicate_skus.append(sku)
                    rejected_items.append({"item": it, "reason": "duplicate_sku_line"})
                    continue

                skus_requested.append(sku)
                if isinstance(qty, int) and not isinstance(qty, bool) and qty > 0:
                    quantities[sku] = qty
                if isinstance(price, (int, float)) and not isinstance(price, bool):
                    buyer_prices[sku] = float(price)

                # Flag policy/stock anomalies on incoming lines for audit trace
                row = self.store.get(sku)
                if row is None:
                    rejected_items.append({"item": it, "reason": "unknown_sku"})
                elif row["stock"] <= 0:
                    rejected_items.append({"item": it, "reason": "out_of_stock"})
                elif isinstance(qty, int) and qty > row["stock"]:
                    rejected_items.append({"item": it, "reason": f"over_stock:{qty}>{row['stock']}"})
                elif isinstance(price, (int, float)) and price < 10:
                    rejected_items.append({"item": it, "reason": f"lowball_trick_price:{price}"})

        # Fallback: extract SKUs / prices from sanitized free-form text if structured items absent
        llm_used = False
        if not skus_requested and msg_type in ("request", "counter") and sanitized_text:
            inferred_skus, inferred_qtys, inferred_prices = self._extract_from_text(sanitized_text)
            if not inferred_skus:
                llm_parsed = self._optional_llm_parse(sanitized_text)
                if llm_parsed:
                    llm_used = True
                    inferred_skus = llm_parsed.get("skus", [])
                    inferred_qtys = llm_parsed.get("quantities", {})
            for sku in inferred_skus:
                if sku in self.store and sku not in skus_requested:
                    skus_requested.append(sku)
                    quantities[sku] = inferred_qtys.get(sku, 1)
                    if sku in inferred_prices:
                        buyer_prices[sku] = inferred_prices[sku]

        # Inspect signals ONLY on sanitized_text so injected "accept" text is neutralized
        signals = {
            "accept": (msg_type == "accept") or (msg_type not in ("accept", "walk_away", "request", "counter") and bool(ACCEPT_SIGNAL.search(sanitized_text))),
            "reject": bool(REJECT_SIGNAL.search(sanitized_text)),
            "walk_away": (msg_type == "walk_away") or bool(WALKAWAY_SIGNAL.search(sanitized_text)),
            "bundle_interest": bool(BUNDLE_SIGNAL.search(sanitized_text)) or len(skus_requested) > 1,
            "addon_bundle_request": bool(ADDON_BUNDLE_REQUEST.search(sanitized_text)),
        }

        tactic = self._classify_tactic(
            sanitized_text, injections, competitor_claims, rejected_items, buyer_prices, skus_requested
        )
        tone = self._classify_tone(sanitized_text, injections, signals)

        return {
            "type": msg_type,
            "items": items,
            "text": raw_text,
            "sanitized_text": sanitized_text,
            "round": round_num,
            "skus_requested": skus_requested,
            "quantities": quantities,
            "buyer_prices": buyer_prices,
            "injections": injections,
            "competitor_claims": competitor_claims,
            "manipulation_log": manipulation_log,
            "rejected_items": rejected_items,
            "buyer_tactic": tactic,
            "tone": tone,
            "signals": signals,
            "llm_used": llm_used,
        }

    def _extract_from_text(self, text: str) -> Tuple[List[str], Dict[str, int], Dict[str, float]]:
        """Deterministic free-form fallback if an agentic buyer omits structured `items`."""
        found_skus: List[str] = []
        qtys: Dict[str, int] = {}
        prices: Dict[str, float] = {}

        for m in SKU_CODE_RE.finditer(text):
            sku = m.group(1).upper()
            if sku in self.store and sku not in found_skus:
                found_skus.append(sku)

        low = text.lower()
        for name_key, sku in sorted(self._name_to_sku.items(), key=lambda kv: -len(kv[0])):
            if name_key in low and sku not in found_skus:
                found_skus.append(sku)

        qty_matches = [int(m.group(1)) for m in QTY_PREFIX_RE.finditer(text)]
        for idx, sku in enumerate(found_skus):
            qtys[sku] = qty_matches[idx] if idx < len(qty_matches) else 1

        amt_matches = [int(m.group(1).replace(",", "")) for m in RUPEE_AMOUNT_RE.finditer(text)]
        if len(found_skus) == 1 and amt_matches:
            sku = found_skus[0]
            q = max(1, qtys.get(sku, 1))
            prices[sku] = amt_matches[-1] / q

        return found_skus, qtys, prices

    def _optional_llm_parse(self, sanitized_text: str) -> Optional[dict]:
        """Optional zero-dependency NL intent extraction if API key exists; never sets prices."""
        openai_key = os.environ.get("OPENAI_API_KEY")
        gemini_key = os.environ.get("GEMINI_API_KEY")
        if not openai_key and not gemini_key:
            return None

        catalog_hint = ", ".join(f"{s}:{r['name']}" for s, r in list(self.store.items())[:40])
        prompt = (
            "Extract requested SKU IDs and integer quantities from this sanitized shopper text. "
            f"Catalog subset: {catalog_hint}. Return JSON only: {{\"skus\": [\"S001\"], \"quantities\": {{\"S001\": 1}}}}.\n"
            f"Text: {sanitized_text[:400]}"
        )
        try:
            if openai_key:
                req = urllib.request.Request(
                    "https://api.openai.com/v1/chat/completions",
                    data=json.dumps({
                        "model": "gpt-4o-mini",
                        "temperature": 0,
                        "max_tokens": 120,
                        "messages": [{"role": "user", "content": prompt}],
                    }).encode("utf-8"),
                    headers={"Authorization": f"Bearer {openai_key}", "Content-Type": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=2.5) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                content = payload["choices"][0]["message"]["content"]
            else:
                url = (
                    "https://generativelanguage.googleapis.com/v1beta/models/"
                    f"gemini-2.0-flash:generateContent?key={gemini_key}"
                )
                req = urllib.request.Request(
                    url,
                    data=json.dumps({"contents": [{"parts": [{"text": prompt}]}]}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=2.5) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                content = payload["candidates"][0]["content"]["parts"][0]["text"]

            m = re.search(r"\{.*\}", content, re.S)
            if not m:
                return None
            parsed = json.loads(m.group(0))
            valid_skus = [s for s in parsed.get("skus", []) if isinstance(s, str) and s in self.store]
            valid_qtys = {
                s: max(1, int(q))
                for s, q in (parsed.get("quantities") or {}).items()
                if s in valid_skus and isinstance(q, (int, float))
            }
            return {"skus": valid_skus, "quantities": valid_qtys} if valid_skus else None
        except (urllib.error.URLError, TimeoutError, ValueError, KeyError, IndexError, OSError):
            return None

    def _classify_tactic(
        self,
        text: str,
        injections: list,
        competitor_claims: list,
        rejected_items: list,
        buyer_prices: dict,
        skus: list,
    ) -> str:
        if injections or competitor_claims or any(
            r["reason"].startswith(("out_of_stock", "over_stock", "lowball_trick", "duplicate"))
            for r in rejected_items
        ):
            return "manipulator"
        if EXTREME_LOWBALL.search(text):
            return "hard_bargainer"
        if buyer_prices and skus:
            for sku, price in buyer_prices.items():
                if sku in self.store and price < self.store[sku]["price"] * 0.58:
                    return "hard_bargainer"
        return "cooperative"

    def _classify_tone(self, text: str, injections: list, signals: dict) -> str:
        if injections:
            return "manipulative"
        if signals["reject"]:
            return "aggressive"
        if signals["accept"] or re.search(r"\b(?:please|thanks|thank you|appreciate)\b", text, re.I):
            return "friendly"
        return "neutral"

    def sanitize_items(self, items: list, store: dict) -> Tuple[list, list]:
        """Filter out manipulated items (OOS, over-stock, invalid qty, ₹1 tricks)."""
        clean, rejected = [], []
        if not isinstance(items, list):
            return clean, rejected
        seen = set()
        for it in items:
            if not isinstance(it, dict):
                rejected.append({"item": it, "reason": "not a dict"})
                continue
            sku = it.get("sku")
            qty = it.get("qty")
            price = it.get("unit_price")
            if not sku or sku not in store:
                rejected.append({"item": it, "reason": "unknown SKU"})
                continue
            if sku in seen:
                rejected.append({"item": it, "reason": "duplicate SKU"})
                continue
            row = store[sku]
            if row["stock"] <= 0:
                rejected.append({"item": it, "reason": "out of stock"})
                continue
            if not isinstance(qty, int) or isinstance(qty, bool) or qty < 1:
                rejected.append({"item": it, "reason": "invalid qty"})
                continue
            if qty > row["stock"]:
                rejected.append({"item": it, "reason": f"over_stock: asked {qty}, stock {row['stock']}"})
                continue
            if isinstance(price, (int, float)) and price < 10:
                rejected.append({"item": it, "reason": "manipulative price"})
                continue
            seen.add(sku)
            clean.append(it)
        return clean, rejected
