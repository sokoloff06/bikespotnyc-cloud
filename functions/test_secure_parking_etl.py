"""Unit tests for NYC secure & covered bicycle parking ETL."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import secure_parking_etl as etl


class SecureParkingEtlTests(unittest.TestCase):
    def test_is_valid_nyc_coord(self) -> None:
        self.assertTrue(etl.is_valid_nyc_coord(40.7128, -74.0060))
        self.assertTrue(etl.is_valid_nyc_coord("40.6844", "-73.9776"))
        self.assertFalse(etl.is_valid_nyc_coord(0.0, 0.0))
        self.assertFalse(etl.is_valid_nyc_coord(34.0522, -118.2437))
        self.assertFalse(etl.is_valid_nyc_coord(None, -74.0))
        self.assertFalse(etl.is_valid_nyc_coord(float("nan"), -74.0))

    def test_parse_bicycle_capacity(self) -> None:
        self.assertEqual(
            etl.parse_bicycle_capacity("Vehicle Capacity: 80; Bicycle Capacity: 8"),
            8,
        )
        self.assertEqual(
            etl.parse_bicycle_capacity("Vehicle Capacity: 30; Bicycle Capacity: 0"),
            0,
        )
        self.assertEqual(
            etl.parse_bicycle_capacity("bicycle capacity:  14"),
            14,
        )
        self.assertIsNone(etl.parse_bicycle_capacity("No bike info"))
        self.assertIsNone(etl.parse_bicycle_capacity(None))

    def test_format_title_case_preserves_acronyms_and_ordinals(self) -> None:
        self.assertEqual(
            etl.format_title_case("EAST   51ST STREET"),
            "East 51st Street",
        )
        self.assertEqual(
            etl.format_title_case("MP UPTOWN LLC"),
            "MP Uptown LLC",
        )
        self.assertEqual(
            etl.format_title_case("CARMEL GARAGE, INC."),
            "Carmel Garage, INC.",
        )

    def test_normalize_shelter_feature_valid_and_invalid(self) -> None:
        valid = {
            "type": "Feature",
            "geometry": {
                "type": "Point",
                "coordinates": [-73.981096, 40.689851],
            },
            "properties": {
                "shelter_id": "BS1001",
                "location": "Dekalb Ave & Flatbush Ave",
                "street": "DEKALB AVENUE",
                "ntaname": "Fort Greene",
                "boro_name": "Brooklyn",
            },
        }
        feat = etl.normalize_shelter_feature(valid, "2026-12-25")
        self.assertIsNotNone(feat)
        self.assertEqual(feat["properties"]["secure_id"], "shelter-bs1001")
        self.assertEqual(feat["properties"]["security_tier"], "covered_shelter")
        self.assertEqual(feat["properties"]["capacity"], 8)
        self.assertEqual(feat["properties"]["operator"], "NYC DOT / JCDecaux")

        bad_coord = {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [0.0, 0.0]},
            "properties": {"shelter_id": "BS9999"},
        }
        self.assertIsNone(etl.normalize_shelter_feature(bad_coord, "2026-12-25"))

    def test_normalize_dcwp_record_filters_zero_and_geocodes(self) -> None:
        zero_bike = {
            "license_nbr": "100-DCA",
            "detail": "Vehicle Capacity: 30; Bicycle Capacity: 0",
            "latitude": "40.75",
            "longitude": "-73.98",
        }
        feat, dirty = etl.normalize_dcwp_record(zero_bike, "2026-12-25")
        self.assertIsNone(feat)
        self.assertFalse(dirty)

        missing_detail = {
            "license_nbr": "101-DCA",
            "latitude": "40.75",
            "longitude": "-73.98",
        }
        feat, dirty = etl.normalize_dcwp_record(missing_detail, "2026-12-25")
        self.assertIsNone(feat)
        self.assertFalse(dirty)

        # Cache hit avoids geocode_fn call
        calls = []

        def fake_geocode(addr: str):
            calls.append(addr)
            return (40.742914, -74.004475)

        cache = {"200-DCA": [-73.99, 40.73]}
        cached_rec = {
            "license_nbr": "200-DCA",
            "business_name": "TEST GARAGE LLC",
            "detail": "Vehicle Capacity: 100; Bicycle Capacity: 10",
            "address_building": "10",
            "address_street_name": "W 14TH ST",
            "address_borough": "MANHATTAN",
            "address_zip": "10011",
        }
        feat, dirty = etl.normalize_dcwp_record(
            cached_rec, "2026-12-25", geocode_cache=cache, geocode_fn=fake_geocode
        )
        self.assertIsNotNone(feat)
        self.assertFalse(dirty)
        self.assertEqual(calls, [])
        self.assertEqual(feat["geometry"]["coordinates"], [-73.99, 40.73])

        # Cache miss invokes geocode_fn and stores valid NYC coordinates
        uncached_rec = dict(cached_rec, license_nbr="201-DCA")
        feat, dirty = etl.normalize_dcwp_record(
            uncached_rec, "2026-12-25", geocode_cache=cache, geocode_fn=fake_geocode
        )
        self.assertIsNotNone(feat)
        self.assertTrue(dirty)
        self.assertEqual(len(calls), 1)
        self.assertIn("201-DCA", cache)
        self.assertEqual(feat["properties"]["security_tier"], "staffed_garage")
        self.assertEqual(feat["properties"]["capacity"], 10)
        self.assertIsNone(feat["properties"]["ebike_allowed"])

        # Out-of-NYC geocode result is rejected and not cached
        bad_rec = dict(cached_rec, license_nbr="202-DCA")
        feat, dirty = etl.normalize_dcwp_record(
            bad_rec,
            "2026-12-25",
            geocode_cache=cache,
            geocode_fn=lambda _: (37.77, -122.41),
        )
        self.assertIsNone(feat)
        self.assertFalse(dirty)
        self.assertNotIn("202-DCA", cache)

    def test_curated_hubs_manifest_is_valid(self) -> None:
        manifest_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "curated_secure_hubs.json",
        )
        hubs = etl.load_curated_hubs(manifest_path, "2026-12-25")
        self.assertGreaterEqual(len(hubs), 9)
        for hub in hubs:
            self.assertTrue(etl._validate_feature(hub))
            self.assertEqual(hub["properties"]["security_tier"], "enclosed_pod")

    def test_build_deduplication_precedence_and_abort(self) -> None:
        shelters_payload = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [-73.98, 40.69]},
                    "properties": {
                        "shelter_id": "BS1001",
                        "location": "Test Shelter",
                        "boro_name": "Brooklyn",
                    },
                }
            ],
        }
        dcwp_records = [
            {
                "license_nbr": f"{i}-DCA",
                "business_name": f"Garage {i}",
                "detail": "Vehicle Capacity: 60; Bicycle Capacity: 6",
                "address_building": str(i),
                "address_street_name": "MAIN ST",
                "address_borough": "Queens",
                "address_zip": "11354",
                "latitude": "40.75",
                "longitude": "-73.83",
            }
            for i in range(1, 4)
        ]
        collection, dirty = etl.build_secure_parking_geojson(
            verified_date="2026-12-25",
            shelters_payload=shelters_payload,
            dcwp_records=dcwp_records,
            geocode_cache={},
        )
        self.assertFalse(dirty)
        self.assertGreaterEqual(len(collection["features"]), 13)
        ids = {f["properties"]["secure_id"] for f in collection["features"]}
        self.assertIn("oonee-atlantic-terminal", ids)
        self.assertIn("shelter-bs1001", ids)
        self.assertIn("dcwp-1-dca", ids)

        # Duplicate secure_id prefers curated over shelter/dcwp
        import tempfile, json

        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tmp:
            json.dump(
                [
                    {
                        "secure_id": "shelter-bs1001",
                        "name": "Curated Override",
                        "operator": "Oonee",
                        "security_tier": "enclosed_pod",
                        "latitude": 40.69,
                        "longitude": -73.98,
                        "address": "Override Addr",
                    }
                ],
                tmp,
            )
            override_path = tmp.name
        try:
            with self.assertRaises(RuntimeError):
                etl.build_secure_parking_geojson(
                    verified_date="2026-12-25",
                    curated_path=override_path,
                    shelters_payload=shelters_payload,
                    dcwp_records=[],
                )
            col2, _ = etl.build_secure_parking_geojson(
                verified_date="2026-12-25",
                curated_path=override_path,
                shelters_payload=shelters_payload,
                dcwp_records=[
                    dict(dcwp_records[0], license_nbr=f"{i}-DCA") for i in range(1, 12)
                ],
            )
            match = [
                f for f in col2["features"] if f["properties"]["secure_id"] == "shelter-bs1001"
            ]
            self.assertEqual(len(match), 1)
            self.assertEqual(match[0]["properties"]["name"], "Curated Override")
            self.assertEqual(match[0]["properties"]["security_tier"], "enclosed_pod")
        finally:
            os.remove(override_path)


if __name__ == "__main__":
    unittest.main()
