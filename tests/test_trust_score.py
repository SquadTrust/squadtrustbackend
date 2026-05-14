"""Tests for the Trust Score Engine.

Pure unit tests using the component calculator functions.
No DB, no LLM calls needed for these tests.
"""

from __future__ import annotations

import pytest

from app.services.trust_score import (
    TrustScoreResult,
    _age_points,
    _fallback_explanation,
    _fulfillment_points,
    _refund_points,
    _score_to_loan_ceiling,
    _score_to_rank,
    _sentiment_points,
    _softpos_points,
    _velocity_points,
)


# ── Score-to-rank mapping ─────────────────────────────────────────────────────

class TestScoreToRank:
    def test_zero_is_new(self):
        assert _score_to_rank(0) == "New"

    def test_199_is_new(self):
        assert _score_to_rank(199) == "New"

    def test_200_is_building_trust(self):
        assert _score_to_rank(200) == "Building Trust"

    def test_499_is_building_trust(self):
        assert _score_to_rank(499) == "Building Trust"

    def test_500_is_trusted(self):
        assert _score_to_rank(500) == "Trusted"

    def test_749_is_trusted(self):
        assert _score_to_rank(749) == "Trusted"

    def test_750_is_trusted_plus(self):
        assert _score_to_rank(750) == "Trusted+"

    def test_899_is_trusted_plus(self):
        assert _score_to_rank(899) == "Trusted+"

    def test_900_is_elite(self):
        assert _score_to_rank(900) == "SquadTrust Elite"

    def test_1000_is_elite(self):
        assert _score_to_rank(1000) == "SquadTrust Elite"


# ── Loan ceiling mapping ──────────────────────────────────────────────────────

class TestScoreToLoanCeiling:
    def test_below_500_returns_zero(self):
        assert _score_to_loan_ceiling(0) == 0
        assert _score_to_loan_ceiling(499) == 0

    def test_500_returns_25k(self):
        assert _score_to_loan_ceiling(500) == 25_000
        assert _score_to_loan_ceiling(699) == 25_000

    def test_700_returns_100k(self):
        assert _score_to_loan_ceiling(700) == 100_000
        assert _score_to_loan_ceiling(849) == 100_000

    def test_850_returns_500k(self):
        assert _score_to_loan_ceiling(850) == 500_000
        assert _score_to_loan_ceiling(949) == 500_000

    def test_950_returns_2m(self):
        assert _score_to_loan_ceiling(950) == 2_000_000
        assert _score_to_loan_ceiling(1000) == 2_000_000


# ── Component: Fulfillment Rate ───────────────────────────────────────────────

class TestFulfillmentPoints:
    def test_zero_transactions_returns_zero(self):
        assert _fulfillment_points(0, 0) == 0.0

    def test_perfect_fulfillment_returns_350(self):
        assert _fulfillment_points(10, 10) == pytest.approx(350.0)

    def test_partial_fulfillment(self):
        pts = _fulfillment_points(8, 10)
        assert pts == pytest.approx(280.0)

    def test_caps_at_350(self):
        pts = _fulfillment_points(100, 100)
        assert pts <= 350.0


# ── Component: Velocity ───────────────────────────────────────────────────────

class TestVelocityPoints:
    def test_zero_returns_zero(self):
        assert _velocity_points(0) == 0.0

    def test_one_transaction_returns_50(self):
        pts = _velocity_points(1)
        assert pts == pytest.approx(50.0)

    def test_ten_transactions_approx_130(self):
        pts = _velocity_points(10)
        assert 120 <= pts <= 145, f"Expected ~130, got {pts}"

    def test_fifty_plus_caps_at_200(self):
        pts = _velocity_points(50)
        assert pts <= 200.0
        assert pts >= 180.0  # Should be close to 200 at 50

    def test_monotonic(self):
        """More transactions = more points."""
        assert _velocity_points(5) > _velocity_points(2)
        assert _velocity_points(20) > _velocity_points(10)


# ── Component: Refund Rate ────────────────────────────────────────────────────

class TestRefundPoints:
    def test_no_transactions_returns_150(self):
        assert _refund_points(0, 0) == 150.0

    def test_zero_refunds_returns_150(self):
        assert _refund_points(0, 10) == 150.0

    def test_five_percent_refunds_returns_100(self):
        # 5% of 100 = 5 refunds
        pts = _refund_points(5, 100)
        assert pts == pytest.approx(100.0, abs=1.0)

    def test_twenty_percent_or_more_returns_zero(self):
        assert _refund_points(20, 100) == 0.0
        assert _refund_points(50, 100) == 0.0

    def test_high_refund_gives_low_score(self):
        pts = _refund_points(15, 100)
        assert pts < 50


# ── Component: Soft POS Volume ────────────────────────────────────────────────

class TestSoftPosPoints:
    def test_zero_volume_returns_zero(self):
        assert _softpos_points(0) == 0.0

    def test_100k_naira_returns_75(self):
        pts = _softpos_points(100_000)
        assert pts == pytest.approx(75.0, abs=5.0)

    def test_1m_naira_returns_150(self):
        pts = _softpos_points(1_000_000)
        assert pts == pytest.approx(150.0, abs=5.0)

    def test_caps_at_150(self):
        pts = _softpos_points(10_000_000)
        assert pts <= 150.0


# ── Component: Sentiment ──────────────────────────────────────────────────────

class TestSentimentPoints:
    def test_minus_1_returns_zero(self):
        assert _sentiment_points(-1.0) == pytest.approx(0.0)

    def test_plus_1_returns_100(self):
        assert _sentiment_points(1.0) == pytest.approx(100.0)

    def test_zero_returns_50(self):
        assert _sentiment_points(0.0) == pytest.approx(50.0)

    def test_out_of_range_clamped(self):
        assert _sentiment_points(-2.0) == 0.0
        assert _sentiment_points(2.0) == 100.0


# ── Component: Account Age ────────────────────────────────────────────────────

class TestAgePoints:
    def test_zero_days_returns_zero(self):
        assert _age_points(0) == 0.0

    def test_30_days_returns_25(self):
        assert _age_points(30) == pytest.approx(25.0)

    def test_90_days_returns_50(self):
        assert _age_points(90) == pytest.approx(50.0)

    def test_over_90_caps_at_50(self):
        assert _age_points(200) == 50.0

    def test_monotonic_up_to_90(self):
        assert _age_points(60) > _age_points(30)
        assert _age_points(90) > _age_points(60)


# ── Integration: Expected score ranges for demo merchants ────────────────────

class TestDemoMerchantExpectedScores:
    """Validate that the demo merchants land in the expected score bands.

    These are calculated by computing expected component scores based on
    the seed_demo.py data, not by running the DB.
    """

    def _compute_total(
        self,
        released: int,
        total_completed: int,
        tx_30d: int,
        refunded: int,
        total: int,
        softpos_naira_30d: float,
        avg_sentiment: float,
        account_days: int,
    ) -> int:
        from app.services.trust_score import (
            _fulfillment_points,
            _velocity_points,
            _refund_points,
            _softpos_points,
            _sentiment_points,
            _age_points,
        )
        if total_completed == 0 and total == 0 and softpos_naira_30d == 0:
            return 0

        score = int(
            _fulfillment_points(released, total_completed)
            + _velocity_points(tx_30d)
            + _refund_points(refunded, total)
            + _softpos_points(softpos_naira_30d)
            + _sentiment_points(avg_sentiment)
            + _age_points(account_days)
        )
        return max(0, min(1000, score))

    def test_aisha_score_in_range(self):
        """Aisha: 11 released, 1 refunded, 12 txns, 5 softpos sales, 14 days."""
        score = self._compute_total(
            released=11,
            total_completed=12,
            tx_30d=12,
            refunded=1,
            total=12,
            softpos_naira_30d=50_000,   # ~5 sales ~₦10k avg
            avg_sentiment=0.8,
            account_days=14,
        )
        assert 650 <= score <= 800, f"Aisha expected 650-800, got {score}"

    def test_tunde_score_is_zero(self):
        """Tunde: brand new, 0 transactions."""
        score = self._compute_total(
            released=0,
            total_completed=0,
            tx_30d=0,
            refunded=0,
            total=0,
            softpos_naira_30d=0,
            avg_sentiment=0.0,
            account_days=0,
        )
        assert score == 0

    def test_chioma_score_in_range(self):
        """Chioma: 28 released, 2 refunded, 30 txns, 22 soft POS, 60 days."""
        score = self._compute_total(
            released=28,
            total_completed=30,
            tx_30d=28,          # most in last 30d
            refunded=2,
            total=30,
            softpos_naira_30d=110_000,  # 22 × ~₦5k avg
            avg_sentiment=0.8,
            account_days=60,
        )
        assert 750 <= score <= 950, f"Chioma expected 750-950, got {score}"
