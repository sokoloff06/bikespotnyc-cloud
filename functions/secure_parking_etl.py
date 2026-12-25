"""ETL pipeline for NYC secure & covered bicycle parking GeoJSON.

Combines three sources into a single normalized FeatureCollection:
1. Curated enclosed pods (Oonee, future Tranzito/MTA hubs) from curated_secure_hubs.json
2. NYC DOT / JCDecaux Bicycle Parking Shelters (dimy-qyej.geojson)
3. NYC DCWP Active Garages with Bicycle Capacity > 0 (w7w3-xahh.json)
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
import re
from typing import Any, Callable
from urllib.parse import urlencode
from urllib.request import urlopen

try:
    import requests
except ImportError:  # pragma: no cover - stdlib fallback for local Python envs
    requests = None  # type: ignore[assignment]


class _UrllibResponse:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def raise_for_status(self) -> None:
        return None

    def json(self) -> Any:
        return json.loads(self._body.decode("utf-8"))


class _UrllibSession:
    def get(
        self, url: str, params: dict[str, Any] | None = None, timeout: int = 60
    ) -> _UrllibResponse:
        full_url = f"{url}?{urlencode(params)}" if params else url
        with urlopen(full_url, timeout=timeout) as resp:
            return _UrllibResponse(resp.read())


def _default_session() -> Any:
    if requests is not None:
        return requests.Session()
    return _UrllibSession()

NYC_LAT_MIN = 40.47
NYC_LAT_MAX = 40.93
NYC_LNG_MIN = -74.27
NYC_LNG_MAX = -73.68

SHELTERS_URL = "https://data.cityofnewyork.us/resource/dimy-qyej.geojson"
DCWP_URL = "https://data.cityofnewyork.us/resource/w7w3-xahh.json"
GEOSEARCH_URL = "https://geosearch.planninglabs.nyc/v2/search"
DEFAULT_APP_TOKEN = "hu9BzKjWNPK6cyPCojkogHuJc"

ALLOWED_TIERS = {"enclosed_pod", "staffed_garage", "covered_shelter"}

_PRESERVED_ACRONYMS = {
    "LLC",
    "INC",
    "NYC",
    "NY",
    "SP+",
    "MPG",
    "GGMC",
    "LAZ",
    "GMC",
    "MP",
    "E",
    "W",
    "N",
    "S",
    "NE",
    "NW",
    "SE",
    "SW",
}

_BIKE_CAPACITY_RE = re.compile(r"bicycle\s+capacity\s*:\s*(\d+)", re.IGNORECASE)
_ORDINAL_RE = re.compile(r"^(\d+)(ST|ND|RD|TH)$", re.IGNORECASE)
_WHITESPACE_RE = re.compile(r"\s+")
_TOKEN_SPLIT_RE = re.compile(r"([/\-(),.;:])")


def _parse_float(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    if value != value:  # NaN check
        return None
    return value


def is_valid_nyc_coord(lat: Any, lng: Any) -> bool:
    """Return True if lat/lng are finite numbers inside the NYC bounding box."""
    lat_f = _parse_float(lat)
    lng_f = _parse_float(lng)
    if lat_f is None or lng_f is None:
        return False
    return (
        NYC_LAT_MIN <= lat_f <= NYC_LAT_MAX
        and NYC_LNG_MIN <= lng_f <= NYC_LNG_MAX
    )


def parse_bicycle_capacity(detail: str | None) -> int | None:
    """Extract positive or zero bicycle capacity from DCWP detail text."""
    if not detail or not isinstance(detail, str):
        return None
    match = _BIKE_CAPACITY_RE.search(detail)
    if not match:
        return None
    return int(match.group(1))


def _title_token(token: str) -> str:
    if not token:
        return token
    upper = token.upper()
    if upper in _PRESERVED_ACRONYMS:
        return upper
    ord_match = _ORDINAL_RE.match(token)
    if ord_match:
        return f"{ord_match.group(1)}{ord_match.group(2).lower()}"
    if token.isdigit():
        return token
    return token[0].upper() + token[1:].lower()


def format_title_case(raw: str | None) -> str:
    """Collapse extra whitespace and normalize ALL-CAPS NYC records cleanly."""
    if not raw or not isinstance(raw, str):
        return ""
    collapsed = _WHITESPACE_RE.sub(" ", raw.strip())
    if not collapsed:
        return ""
    words = collapsed.split(" ")
    normalized_words: list[str] = []
    for word in words:
        parts = _TOKEN_SPLIT_RE.split(word)
        normalized_words.append("".join(_title_token(p) for p in parts))
    return " ".join(normalized_words)


def _clean_str(raw: Any) -> str | None:
    if raw is None:
        return None
    text = _WHITESPACE_RE.sub(" ", str(raw).strip())
    if not text or text.lower() == "null":
        return None
    return text


def normalize_shelter_feature(
    raw_feature: dict[str, Any], verified_date: str
) -> dict[str, Any] | None:
    """Normalize a single NYC DOT / JCDecaux Bicycle Parking Shelter feature."""
    if not isinstance(raw_feature, dict):
        return None
    geom = raw_feature.get("geometry") or {}
    coords = geom.get("coordinates") if isinstance(geom, dict) else None
    if not isinstance(coords, list) or len(coords) < 2:
        return None
    lng, lat = _parse_float(coords[0]), _parse_float(coords[1])
    if not is_valid_nyc_coord(lat, lng):
        return None

    props = raw_feature.get("properties") or {}
    shelter_id = _clean_str(props.get("shelter_id"))
    if not shelter_id:
        return None

    location = _clean_str(props.get("location"))
    street = format_title_case(_clean_str(props.get("street")))
    neighborhood = _clean_str(props.get("ntaname"))
    borough = _clean_str(props.get("boro_name"))
    address = location or street or "NYC DOT Bike Shelter"
    if borough and borough.lower() not in address.lower():
        full_address = f"{address}, {borough}, NY"
    else:
        full_address = address

    return {
        "type": "Feature",
        "geometry": {
            "type": "Point",
            "coordinates": [round(lng, 6), round(lat, 6)],
        },
        "properties": {
            "secure_id": f"shelter-{shelter_id.lower()}",
            "name": f"DOT Bike Shelter — {location or street or shelter_id}",
            "operator": "NYC DOT / JCDecaux",
            "security_tier": "covered_shelter",
            "address": full_address,
            "borough": borough,
            "neighborhood": neighborhood,
            "access_type": "public_open",
            "price_summary": "Free · Open covered racks",
            "hours": "24/7",
            "capacity": 8,
            "ebike_allowed": True,
            "charging_available": False,
            "booking_url": None,
            "source": "dot_dimy_qyej",
            "last_verified": verified_date,
        },
    }


def _build_dcwp_address(record: dict[str, Any]) -> str:
    building = _clean_str(record.get("address_building")) or ""
    street = format_title_case(_clean_str(record.get("address_street_name")))
    borough = format_title_case(_clean_str(record.get("address_borough")))
    zipcode = _clean_str(record.get("address_zip")) or ""
    street_line = " ".join(part for part in (building, street) if part).strip()
    city_state = " ".join(
        part for part in (f"{borough}, NY" if borough else "New York, NY", zipcode) if part
    ).strip()
    if street_line and city_state:
        return f"{street_line}, {city_state}"
    return street_line or city_state


def normalize_dcwp_record(
    record: dict[str, Any],
    verified_date: str,
    geocode_cache: dict[str, list[float]] | None = None,
    geocode_fn: Callable[[str], tuple[float, float] | None] | None = None,
) -> tuple[dict[str, Any] | None, bool]:
    """Normalize an active DCWP garage record with bicycle capacity > 0.

    Returns (feature_or_none, cache_updated).
    """
    if not isinstance(record, dict):
        return None, False

    capacity = parse_bicycle_capacity(record.get("detail"))
    if capacity is None or capacity <= 0:
        return None, False

    license_nbr = _clean_str(record.get("license_nbr"))
    if not license_nbr:
        return None, False

    address = _build_dcwp_address(record)
    borough = format_title_case(_clean_str(record.get("address_borough"))) or None

    lat = _parse_float(record.get("latitude"))
    lng = _parse_float(record.get("longitude"))
    cache_updated = False

    if not is_valid_nyc_coord(lat, lng):
        if geocode_cache is not None and license_nbr in geocode_cache:
            cached = geocode_cache[license_nbr]
            if (
                isinstance(cached, list)
                and len(cached) == 2
                and is_valid_nyc_coord(cached[1], cached[0])
            ):
                lng, lat = float(cached[0]), float(cached[1])
            else:
                return None, False
        elif geocode_fn is not None and address:
            geocoded = geocode_fn(address)
            if geocoded is not None and is_valid_nyc_coord(geocoded[0], geocoded[1]):
                lat, lng = float(geocoded[0]), float(geocoded[1])
                if geocode_cache is not None:
                    geocode_cache[license_nbr] = [round(lng, 6), round(lat, 6)]
                    cache_updated = True
            else:
                return None, False
        else:
            return None, False

    dba = _clean_str(record.get("dba_trade_name"))
    business_name = _clean_str(record.get("business_name"))
    display_name = format_title_case(dba or business_name or "Licensed Garage")
    operator = format_title_case(dba or business_name or "NYC Licensed Garage")
    phone = _clean_str(record.get("contact_phone"))

    feature = {
        "type": "Feature",
        "geometry": {
            "type": "Point",
            "coordinates": [round(lng, 6), round(lat, 6)],
        },
        "properties": {
            "secure_id": f"dcwp-{license_nbr.lower()}",
            "name": display_name,
            "operator": operator,
            "security_tier": "staffed_garage",
            "address": address,
            "borough": borough,
            "neighborhood": None,
            "access_type": "paid_garage",
            "price_summary": "Paid garage · Verify rates & access",
            "hours": "Hours vary — check garage",
            "capacity": capacity,
            "contact_phone": phone,
            "ebike_allowed": None,
            "charging_available": False,
            "booking_url": None,
            "source": "dcwp_w7w3_xahh",
            "last_verified": verified_date,
        },
    }
    return feature, cache_updated


def load_curated_hubs(path: str, verified_date: str) -> list[dict[str, Any]]:
    """Load and validate curated enclosed pod definitions into GeoJSON features."""
    with open(path, "r", encoding="utf-8") as handle:
        entries = json.load(handle)
    if not isinstance(entries, list):
        raise ValueError("curated_secure_hubs.json must contain a JSON array")

    features: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        secure_id = _clean_str(entry.get("secure_id"))
        tier = _clean_str(entry.get("security_tier"))
        lat = _parse_float(entry.get("latitude"))
        lng = _parse_float(entry.get("longitude"))
        if not secure_id or tier not in ALLOWED_TIERS or not is_valid_nyc_coord(lat, lng):
            raise ValueError(f"Invalid curated hub entry: {entry!r}")

        features.append(
            {
                "type": "Feature",
                "geometry": {
                    "type": "Point",
                    "coordinates": [round(lng, 6), round(lat, 6)],
                },
                "properties": {
                    "secure_id": secure_id,
                    "name": _clean_str(entry.get("name")) or secure_id,
                    "operator": _clean_str(entry.get("operator")) or "Curated Operator",
                    "security_tier": tier,
                    "address": _clean_str(entry.get("address")) or "",
                    "borough": _clean_str(entry.get("borough")),
                    "neighborhood": _clean_str(entry.get("neighborhood")),
                    "access_type": _clean_str(entry.get("access_type")) or "app_membership",
                    "price_summary": _clean_str(entry.get("price_summary")),
                    "hours": _clean_str(entry.get("hours")),
                    "capacity": int(entry["capacity"]) if entry.get("capacity") is not None else None,
                    "ebike_allowed": entry.get("ebike_allowed"),
                    "charging_available": bool(entry.get("charging_available", False)),
                    "booking_url": _clean_str(entry.get("booking_url")),
                    "source": _clean_str(entry.get("source")) or "curated",
                    "last_verified": _clean_str(entry.get("last_verified")) or verified_date,
                },
            }
        )
    return features


def _validate_feature(feature: dict[str, Any]) -> bool:
    if not isinstance(feature, dict) or feature.get("type") != "Feature":
        return False
    geom = feature.get("geometry")
    if not isinstance(geom, dict) or geom.get("type") != "Point":
        return False
    coords = geom.get("coordinates")
    if not isinstance(coords, list) or len(coords) != 2:
        return False
    if not is_valid_nyc_coord(coords[1], coords[0]):
        return False
    props = feature.get("properties")
    if not isinstance(props, dict):
        return False
    if not props.get("secure_id") or props.get("security_tier") not in ALLOWED_TIERS:
        return False
    return True


def _geosearch_nyc(
    address: str, session: Any
) -> tuple[float, float] | None:
    try:
        resp = session.get(
            GEOSEARCH_URL,
            params={"text": address, "size": 1},
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        features = data.get("features") if isinstance(data, dict) else None
        if not features:
            return None
        coords = (features[0].get("geometry") or {}).get("coordinates")
        if not isinstance(coords, list) or len(coords) < 2:
            return None
        lng, lat = _parse_float(coords[0]), _parse_float(coords[1])
        if not is_valid_nyc_coord(lat, lng):
            return None
        return lat, lng
    except Exception as exc:
        print(f"GeoSearch lookup failed for '{address}': {exc}")
        return None


def _fetch_dcwp_records(
    app_token: str, session: Any, limit: int = 5000
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    offset = 0
    while True:
        params = {
            "$$app_token": app_token,
            "$where": "business_category='Garage & Parking Lot' AND license_status='Active'",
            "$limit": limit,
            "$offset": offset,
        }
        resp = session.get(DCWP_URL, params=params, timeout=60)
        resp.raise_for_status()
        page = resp.json()
        if not isinstance(page, list) or not page:
            break
        records.extend(page)
        if len(page) < limit:
            break
        offset += limit
    return records


def build_secure_parking_geojson(
    app_token: str = DEFAULT_APP_TOKEN,
    verified_date: str | None = None,
    geocode_cache: dict[str, list[float]] | None = None,
    curated_path: str | None = None,
    max_geocode_lookups: int = 50,
    session: Any = None,
    shelters_payload: dict[str, Any] | None = None,
    dcwp_records: list[dict[str, Any]] | None = None,
    geocode_fn: Callable[[str], tuple[float, float] | None] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Fetch, normalize, deduplicate, and validate secure parking GeoJSON.

    Deduplication precedence: curated > shelters > dcwp.
    Returns (feature_collection, cache_dirty).
    """
    date_str = verified_date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    cache = geocode_cache if geocode_cache is not None else {}
    cache_dirty = False
    http = session or _default_session()
    resolved_curated = curated_path or os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "curated_secure_hubs.json",
    )

    curated_features = load_curated_hubs(resolved_curated, date_str)

    if shelters_payload is None:
        resp = http.get(
            SHELTERS_URL,
            params={"$$app_token": app_token, "$limit": 500},
            timeout=60,
        )
        resp.raise_for_status()
        shelters_payload = resp.json()

    shelter_features: list[dict[str, Any]] = []
    if isinstance(shelters_payload, dict):
        for raw in shelters_payload.get("features") or []:
            normalized = normalize_shelter_feature(raw, date_str)
            if normalized is not None:
                shelter_features.append(normalized)

    if dcwp_records is None:
        dcwp_records = _fetch_dcwp_records(app_token, http)

    lookups_used = 0
    base_geocode_fn = geocode_fn or (lambda addr: _geosearch_nyc(addr, http))

    def _limited_geocode(addr: str) -> tuple[float, float] | None:
        nonlocal lookups_used
        if lookups_used >= max_geocode_lookups:
            return None
        lookups_used += 1
        return base_geocode_fn(addr)

    dcwp_features: list[dict[str, Any]] = []
    for record in dcwp_records:
        normalized, updated = normalize_dcwp_record(
            record,
            date_str,
            geocode_cache=cache,
            geocode_fn=_limited_geocode,
        )
        if updated:
            cache_dirty = True
        if normalized is not None:
            dcwp_features.append(normalized)

    # Deduplicate by secure_id with precedence: curated > shelters > dcwp
    by_id: dict[str, dict[str, Any]] = {}
    for feature in dcwp_features:
        if _validate_feature(feature):
            by_id[feature["properties"]["secure_id"]] = feature
    for feature in shelter_features:
        if _validate_feature(feature):
            by_id[feature["properties"]["secure_id"]] = feature
    for feature in curated_features:
        if _validate_feature(feature):
            by_id[feature["properties"]["secure_id"]] = feature

    all_features = list(by_id.values())
    if len(all_features) < 10:
        raise RuntimeError(
            f"Secure parking ETL produced only {len(all_features)} features; aborting upload."
        )

    return {"type": "FeatureCollection", "features": all_features}, cache_dirty


def _cli() -> None:
    parser = argparse.ArgumentParser(
        description="Build normalized NYC secure parking GeoJSON snapshot."
    )
    parser.add_argument("--output", required=True, help="Output GeoJSON file path")
    parser.add_argument(
        "--geocode-cache",
        default=None,
        help="Optional JSON file path for caching DCWP geocoding lookups",
    )
    parser.add_argument(
        "--app-token",
        default=DEFAULT_APP_TOKEN,
        help="NYC Open Data Socrata app token",
    )
    args = parser.parse_args()

    cache: dict[str, list[float]] = {}
    if args.geocode_cache and os.path.exists(args.geocode_cache):
        with open(args.geocode_cache, "r", encoding="utf-8") as handle:
            loaded = json.load(handle)
            if isinstance(loaded, dict):
                cache = loaded

    collection, cache_dirty = build_secure_parking_geojson(
        app_token=args.app_token,
        geocode_cache=cache,
    )

    out_dir = os.path.dirname(os.path.abspath(args.output))
    os.makedirs(out_dir, exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as handle:
        json.dump(collection, handle, separators=(",", ":"))

    if args.geocode_cache and cache_dirty:
        cache_dir = os.path.dirname(os.path.abspath(args.geocode_cache))
        os.makedirs(cache_dir, exist_ok=True)
        with open(args.geocode_cache, "w", encoding="utf-8") as handle:
            json.dump(cache, handle, indent=2)

    tier_counts: dict[str, int] = {}
    for feat in collection["features"]:
        tier = feat["properties"]["security_tier"]
        tier_counts[tier] = tier_counts.get(tier, 0) + 1
    size_bytes = os.path.getsize(args.output)
    print(
        f"Wrote {len(collection['features'])} features ({size_bytes} bytes) "
        f"to {args.output}: {tier_counts}"
    )


if __name__ == "__main__":
    _cli()
