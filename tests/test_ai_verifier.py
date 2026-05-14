"""Tests for the AI Delivery Verification service.

Uses pure unit tests — no DB, no Anthropic API calls.
The verifier is tested with mocked DB sessions and mocked LLM calls.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services.ai_verifier import (
    LogisticsSimulator,
    VerificationResult,
    _rule_based_fallback,
)


# ── LogisticsSimulator ───────────────────────────────────────────────────────

class TestLogisticsSimulator:
    def test_same_id_always_returns_same_result(self):
        """Determinism: same escrow ID → same logistics outcome."""
        eid = uuid.uuid4()
        result_a = LogisticsSimulator.get_status(eid)
        result_b = LogisticsSimulator.get_status(eid)
        assert result_a == result_b

    def test_different_ids_can_produce_different_results(self):
        """Sanity: the simulator covers multiple outcomes across many IDs."""
        statuses = set()
        for _ in range(200):
            status = LogisticsSimulator.get_status(uuid.uuid4()).get("status")
            statuses.add(status)
        assert len(statuses) >= 2, "Expected at least 2 distinct logistics outcomes"

    def test_result_has_status_key(self):
        result = LogisticsSimulator.get_status(uuid.uuid4())
        assert "status" in result
        assert result["status"] in ("delivered", "in_transit", "no_data")


# ── Rule-based fallback ──────────────────────────────────────────────────────

class TestRuleBasedFallback:
    def _make_chat_log(self, message: str, sender: str = "buyer") -> MagicMock:
        log = MagicMock()
        log.message = message
        log.sender = MagicMock()
        log.sender.value = sender
        return log

    def test_delivered_with_positive_chat_approves(self):
        logistics = {"status": "delivered"}
        chats = [self._make_chat_log("Received it, thanks!")]
        result = _rule_based_fallback(logistics, chats, 15_000)

        assert result["verdict"] == "approve_release"
        assert result["confidence"] > 0.75

    def test_dispute_keywords_reject(self):
        logistics = {"status": "delivered"}
        chats = [self._make_chat_log("This is a scam, I want a refund now!")]
        result = _rule_based_fallback(logistics, chats, 5_000)

        assert result["verdict"] == "reject_release"
        assert result["confidence"] > 0.75
        assert "buyer_dispute_keywords_detected" in result["red_flags"]

    def test_no_data_logistics_needs_review(self):
        logistics = {"status": "no_data"}
        chats = [self._make_chat_log("Where is my package?")]
        result = _rule_based_fallback(logistics, chats, 10_000)

        assert result["verdict"] == "needs_human_review"

    def test_empty_chat_logs_defaults_to_review(self):
        logistics = {"status": "in_transit"}
        result = _rule_based_fallback(logistics, [], 20_000)

        assert result["verdict"] == "needs_human_review"

    def test_sentiment_score_present(self):
        logistics = {"status": "delivered"}
        chats = [self._make_chat_log("Received, thank you!")]
        result = _rule_based_fallback(logistics, chats, 5_000)

        assert "buyer_sentiment_score" in result
        assert -1.0 <= result["buyer_sentiment_score"] <= 1.0


# ── VerificationResult model ─────────────────────────────────────────────────

class TestVerificationResult:
    def test_valid_verdict_values(self):
        for verdict in ("approve_release", "reject_release", "needs_human_review"):
            result = VerificationResult(
                verdict=verdict,
                confidence=0.8,
                reasoning="Test reasoning",
                red_flags=[],
                signals_used={},
            )
            assert result.verdict == verdict

    def test_confidence_range(self):
        result = VerificationResult(
            verdict="needs_human_review",
            confidence=0.999,
            reasoning="High confidence needed review",
            red_flags=["some_flag"],
            signals_used={"test": True},
        )
        assert result.confidence == 0.999

    def test_default_sentiment_is_zero(self):
        result = VerificationResult(
            verdict="approve_release",
            confidence=0.9,
            reasoning="Fine",
            red_flags=[],
            signals_used={},
        )
        assert result.buyer_sentiment_score == 0.0
