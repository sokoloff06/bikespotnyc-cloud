"""Unit tests for crowd verification summary aggregation."""

from __future__ import annotations

from datetime import datetime, timezone
import unittest

import crowd_aggregation


class TestCrowdAggregation(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 12, 25, 15, 0, tzinfo=timezone.utc)

    def test_empty_votes_returns_unknown(self) -> None:
        summary = crowd_aggregation.compute_spot_summary(
            "S.001", [], now=self.now
        )
        self.assertEqual(summary["siteId"], "S.001")
        self.assertEqual(summary["totalVotes"], 0)
        self.assertEqual(summary["consensus"], "unknown")
        self.assertIsNone(summary["latestPhotoPath"])
        self.assertIsNone(summary["lastVerifiedAt"])

    def test_verified_consensus_when_still_there_ties_or_wins(self) -> None:
        votes = [
            {
                "uid": "u1",
                "status": "still_there",
                "updatedAt": datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc),
                "photoPath": "",
                "photoHidden": False,
            },
            {
                "uid": "u2",
                "status": "damaged",
                "updatedAt": datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc),
                "photoPath": "",
                "photoHidden": False,
            },
        ]
        summary = crowd_aggregation.compute_spot_summary(
            "S.002", votes, now=self.now
        )
        self.assertEqual(summary["consensus"], "verified")
        self.assertEqual(summary["stillThereCount"], 1)
        self.assertEqual(summary["damagedCount"], 1)
        self.assertEqual(summary["lastVerifiedAt"], "2026-12-20T10:00:00Z")

    def test_issue_priority_and_tie_break_by_recency(self) -> None:
        votes = [
            {
                "uid": "u1",
                "status": "missing",
                "updatedAt": datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc),
            },
            {
                "uid": "u2",
                "status": "damaged",
                "updatedAt": datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc),
            },
        ]
        summary = crowd_aggregation.compute_spot_summary(
            "S.003", votes, now=self.now
        )
        self.assertEqual(summary["consensus"], "damaged")
        self.assertEqual(summary["missingCount"], 1)
        self.assertEqual(summary["damagedCount"], 1)

    def test_hidden_photo_excluded_falls_back_to_next_newest_photo(self) -> None:
        votes = [
            {
                "uid": "u_old",
                "status": "still_there",
                "updatedAt": datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc),
                "photoPath": "spot_photos/S.004/u_old.jpg",
                "photoHidden": False,
            },
            {
                "uid": "u_flagged",
                "status": "damaged",
                "updatedAt": datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc),
                "photoPath": "spot_photos/S.004/u_flagged.jpg",
                "photoHidden": True,
            },
        ]
        summary = crowd_aggregation.compute_spot_summary(
            "S.004", votes, now=self.now
        )
        self.assertEqual(
            summary["latestPhotoPath"], "spot_photos/S.004/u_old.jpg"
        )
        self.assertEqual(summary["latestPhotoUid"], "u_old")

    def test_recent_window_overrides_stale_votes(self) -> None:
        votes = [
            {
                "uid": "u_stale_1",
                "status": "still_there",
                "updatedAt": datetime(2025, 1, 1, 10, 0, tzinfo=timezone.utc),
            },
            {
                "uid": "u_stale_2",
                "status": "still_there",
                "updatedAt": datetime(2025, 1, 2, 10, 0, tzinfo=timezone.utc),
            },
            {
                "uid": "u_recent",
                "status": "missing",
                "updatedAt": datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc),
            },
        ]
        summary = crowd_aggregation.compute_spot_summary(
            "S.005", votes, now=self.now
        )
        self.assertEqual(summary["totalVotes"], 3)
        self.assertEqual(summary["consensus"], "missing")


if __name__ == "__main__":
    unittest.main()
