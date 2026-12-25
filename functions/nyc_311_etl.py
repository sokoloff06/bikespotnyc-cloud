"""ETL helpers for fetching open NYC 311 DOT Bike Rack service requests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import requests

NYC_311_ENDPOINT = "https://data.cityofnewyork.us/resource/erm2-nwe9.json"
DEFAULT_APP_TOKEN = "hu9BzKjWNPK6cyPCojkogHuJc"

# Loose NYC bounding box matching mobile app & secure parking ETL.
NYC_LAT_MIN = 40.47
NYC_LAT_MAX = 40.92
NYC_LNG_MIN = -74.27
NYC_LNG_MAX = -73.68


def _parse_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed


def _is_within_nyc_bbox(lat: float, lng: float) -> bool:
    return (
        NYC_LAT_MIN <= lat <= NYC_LAT_MAX
        and NYC_LNG_MIN <= lng <= NYC_LNG_MAX
    )


def _clean_str(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def normalize_311_ticket(raw: dict[str, Any]) -> dict[str, Any] | None:
    """Normalizes a raw NYC Open Data erm2-nwe9 row into a compact ticket dict.

    Returns None when coordinates are missing, invalid, or outside NYC bbox,
    or when required identifiers are absent.
    """
    ticket_id = _clean_str(raw.get("unique_key"))
    if not ticket_id:
        return None

    lat = _parse_float(raw.get("latitude"))
    lng = _parse_float(raw.get("longitude"))
    if lat is None or lng is None:
        location = raw.get("location")
        if isinstance(location, dict):
            coords = location.get("coordinates")
            if isinstance(coords, (list, tuple)) and len(coords) >= 2:
                lng = _parse_float(coords[0])
                lat = _parse_float(coords[1])

    if lat is None or lng is None or not _is_within_nyc_bbox(lat, lng):
        return None

    return {
        "ticket_id": ticket_id,
        "created_date": _clean_str(raw.get("created_date")),
        "descriptor": _clean_str(raw.get("descriptor")) or "Bike Rack Issue",
        "status": _clean_str(raw.get("status")) or "Open",
        "resolution_description": _clean_str(raw.get("resolution_description")),
        "incident_address": _clean_str(raw.get("incident_address")),
        "borough": _clean_str(raw.get("borough")),
        "latitude": round(lat, 6),
        "longitude": round(lng, 6),
    }


def build_nyc_311_tickets_payload(
    raw_rows: list[dict[str, Any]],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Builds the uploaded JSON payload from raw NYC Open Data rows."""
    timestamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    tickets: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for row in raw_rows:
        if not isinstance(row, dict):
            continue
        ticket = normalize_311_ticket(row)
        if ticket is None or ticket["ticket_id"] in seen_ids:
            continue
        seen_ids.add(ticket["ticket_id"])
        tickets.append(ticket)

    return {
        "generated_at": timestamp.isoformat().replace("+00:00", "Z"),
        "count": len(tickets),
        "tickets": tickets,
    }


def fetch_open_nyc_311_bike_rack_tickets(
    *,
    app_token: str = DEFAULT_APP_TOKEN,
    lookback_days: int = 180,
    limit: int = 1000,
    now: datetime | None = None,
    timeout_sec: int = 60,
    session: Any | None = None,
) -> dict[str, Any]:
    """Queries NYC Open Data erm2-nwe9 for recent open DOT Bike Rack tickets."""
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cutoff = (current - timedelta(days=lookback_days)).strftime(
        "%Y-%m-%dT%H:%M:%S"
    )
    where_clause = (
        "agency='DOT' AND complaint_type='Bike Rack' "
        "AND status IN ('Open','In Progress','Pending','Assigned') "
        f"AND created_date >= '{cutoff}'"
    )
    params = {
        "$$app_token": app_token,
        "$limit": limit,
        "$order": "created_date DESC",
        "$where": where_clause,
    }
    client = session or requests
    response = client.get(NYC_311_ENDPOINT, params=params, timeout=timeout_sec)
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, list):
        return build_nyc_311_tickets_payload([], now=current)
    return build_nyc_311_tickets_payload(data, now=current)
