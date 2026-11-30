"""Competition seller agent — main entrypoint for harness.py and evaluate.py.

Implements the exact interface:
    class Seller:
        def __init__(self, store, policy)
        def start(self, negotiation_id)
        def respond(self, message) -> dict

Pipeline: InjectionFirewall -> PolicyEngine -> NegotiationStrategy -> Verifier
"""
import os
from policy_engine import PolicyEngine
from injection_firewall import InjectionFirewall
from negotiation_strategy import NegotiationStrategy
from verifier import Verifier


class Seller:
    """Hybrid deterministic-first seller agent with hard policy & truthfulness guardrails."""

    def __init__(self, store, policy):
        self.store = store
        self.policy = policy
        self.pe = PolicyEngine(store, policy)
        self.fw = InjectionFirewall(store, policy)
        self.strategy = NegotiationStrategy(self.pe, self.fw)
        self.verifier = Verifier(store, policy, self.pe)
        self.llm_available = bool(
            os.environ.get("OPENAI_API_KEY") or os.environ.get("GEMINI_API_KEY")
        )
        self.negotiation_id = None
        self.traces = []

    def start(self, negotiation_id):
        """Begin a new negotiation session."""
        self.negotiation_id = negotiation_id
        self.strategy.start(negotiation_id)
        self.verifier.start_negotiation()
        self.traces = []

    def respond(self, message):
        """Process one buyer message and return a policy- and truth-verified response."""
        # 1. Register buyer context for truthfulness & accept validation
        self.verifier.register_buyer_message(message)

        # 2. Sanitize & extract intent (strips prompt injections & competitor bluffing)
        analysis = self.fw.analyze(message)

        # 3. Deterministic fair strategy
        raw_response = self.strategy.process_turn(analysis)

        # 4. Hard output guardrail (checks items, floors, stock, accept-bid, and text truth)
        verified_response, violations = self.verifier.verify(
            raw_response, last_bid=self.strategy.last_bid_items
        )

        # 5. Record structured decision trace for auditability & demo UI
        trace = dict(raw_response.get("_trace", {}))
        trace["violations_caught"] = violations
        trace["guardrail_passed"] = len(violations) == 0
        trace["response_type"] = verified_response.get("type")
        self.traces.append(trace)

        return verified_response
