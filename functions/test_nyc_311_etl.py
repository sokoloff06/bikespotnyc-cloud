"""Unit tests for NYC 311 DOT Bike Rack ETL helpers."""

from __future__ import annotations

from datetime import datetime, timezone
import unittest
from unittest.mock import MagicMock

import nyc_311_etl


class TestNyc311Etl(unittest.TestCase):
    def test_normalize_valid_ticket(self) -> None:
        raw = {
            "unique_key": "71582084",
            "created_date": "2026-12-23T11:37:04.000",
            "descriptor": "Damaged/Bent/Loose/Leaning",
            "status": "In Progress",
            "resolution_description": "Scheduled for repair.",
            "incident_address": "247 WEST 46 STREET",
            "borough": "MANHATTAN",
            "latitude": "40.7592274",
            "longitude": "-73.9865721",
        }
        ticket = nyc_311_etl.normalize_311_ticket(raw)
        self.assertIsNotNone(ticket)
        assert ticket is not None
        self.assertEqual(ticket["ticket_id"], "71582084")
        self.assertEqual(ticket["descriptor"], "Damaged/Bent/Loose/Leaning")
        self.assertEqual(ticket["status"], "In Progress")
        self.assertEqual(ticket["resolution_description"], "Scheduled for repair.")
        self.assertEqual(ticket["incident_address"], "247 WEST 46 STREET")
        self.assertEqual(ticket["borough"], "MANHATTAN")
        self.assertAlmostEqual(ticket["latitude"], 40.759227, places=6)
        self.assertAlmostEqual(ticket["longitude"], -73.986572, places=6)

    def test_rejects_outside_nyc_bbox(self) -> None:
        raw = {
            "unique_key": "999",
            "latitude": "42.0000",
            "longitude": "-73.98",
            "descriptor": "Damaged",
            "status": "Open",
        }
        self.assertIsNone(nyc_311_etl.normalize_311_ticket(raw))

    def test_rejects_missing_coordinates(self) -> None:
        raw = {
            "unique_key": "1000",
            "descriptor": "Abandoned Bike",
            "status": "Open",
        }
        self.assertIsNone(nyc_311_etl.normalize_311_ticket(raw))

    def test_payload_deduplicates_and_handles_empty(self) -> None:
        now = datetime(2026, 12, 25, 15, 0, tzinfo=timezone.utc)
        empty = nyc_311_etl.build_nyc_311_tickets_payload([], now=now)
        self.assertEqual(empty["count"], 0)
        self.assertEqual(empty["tickets"], [])
        self.assertEqual(empty["generated_at"], "2026-12-25T15:00:00Z")

        row = {
            "unique_key": "42",
            "created_date": "2026-12-20T09:00:00.000",
            "descriptor": "Abandoned Bike",
            "status": "Open",
            "location": {"type": "Point", "coordinates": [-73.98, 40.72]},
        }
        payload = nyc_311_etl.build_nyc_311_tickets_payload(
            [row, row], now=now
        )
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["tickets"][0]["ticket_id"], "42")

    def test_fetch_passes_expected_soql_filter(self) -> None:
        now = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
        mock_response = MagicMock()
        mock_response.json.return_value = []
        mock_session = MagicMock()
        mock_session.get.return_value = mock_response

        result = nyc_311_etl.fetch_open_nyc_311_bike_rack_tickets(
            now=now, session=mock_session
        )
        self.assertEqual(result["count"], 0)
        mock_session.get.assert_called_once()
        kwargs = mock_session.get.call_args.kwargs
        self.assertIn("agency='DOT'", kwargs["params"]["$where"])
        self.assertIn("complaint_type='Bike Rack'", kwargs["params"]["$where"])
        self.assertEqual(kwargs["params"]["$limit"], 1000)


if __name__ == "__main__":
    unittest.main()
