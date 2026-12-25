"""Pure aggregation helpers for BikeSpotNYC crowd verification summaries."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

VOTE_STATUS_FIELDS = {
    "still_there": "stillThereCount",
    "missing": "missingCount",
    "damaged": "damagedCount",
    "blocked": "blockedCount",
}
ISSUE_STATUSES = ("missing", "damaged", "blocked")
RECENT_WINDOW_DAYS = 180


def _to_utc_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    return None


def _iso_or_none(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def compute_spot_summary(
    site_id: str,
    votes: list[dict[str, Any]],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Computes aggregated spot verification counts, consensus, and photo info."""
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cutoff = current - timedelta(days=RECENT_WINDOW_DAYS)

    counts = {
        "still_there": 0,
        "missing": 0,
        "damaged": 0,
        "blocked": 0,
    }
    recent_counts = {
        "still_there": 0,
        "missing": 0,
        "damaged": 0,
        "blocked": 0,
    }
    issue_latest_ts: dict[str, datetime] = {}
    recent_issue_latest_ts: dict[str, datetime] = {}

    last_verified_at: datetime | None = None
    latest_photo: tuple[datetime, str, str] | None = None
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)

    total_votes = 0
    for vote in votes:
        if not isinstance(vote, dict):
            continue
        status = vote.get("status")
        if status not in counts:
            continue
        total_votes += 1
        counts[status] += 1

        updated_dt = _to_utc_datetime(vote.get("updatedAt"))
        effective_dt = updated_dt or epoch

        if updated_dt is not None and updated_dt >= cutoff:
            recent_counts[status] += 1
            if status in ISSUE_STATUSES:
                prev = recent_issue_latest_ts.get(status)
                if prev is None or updated_dt > prev:
                    recent_issue_latest_ts[status] = updated_dt

        if status == "still_there":
            if updated_dt is not None and (
                last_verified_at is None or updated_dt > last_verified_at
            ):
                last_verified_at = updated_dt
        elif status in ISSUE_STATUSES:
            prev = issue_latest_ts.get(status)
            if prev is None or effective_dt > prev:
                issue_latest_ts[status] = effective_dt

        photo_path = vote.get("photoPath")
        photo_hidden = bool(vote.get("photoHidden", False))
        uid = vote.get("uid") or ""
        if (
            isinstance(photo_path, str)
            and photo_path.strip()
            and not photo_hidden
        ):
            candidate = (effective_dt, photo_path.strip(), str(uid).strip())
            if latest_photo is None or candidate[0] > latest_photo[0]:
                latest_photo = candidate

    if total_votes == 0:
        consensus = "unknown"
    else:
        has_recent = sum(recent_counts.values()) > 0
        eval_counts = recent_counts if has_recent else counts
        eval_issue_ts = recent_issue_latest_ts if has_recent else issue_latest_ts

        still_count = eval_counts["still_there"]
        issue_total = (
            eval_counts["missing"]
            + eval_counts["damaged"]
            + eval_counts["blocked"]
        )
        if still_count > 0 and still_count >= issue_total:
            consensus = "verified"
        else:
            best_issue = max(
                ISSUE_STATUSES,
                key=lambda s: (
                    eval_counts[s],
                    eval_issue_ts.get(s, epoch),
                ),
            )
            consensus = best_issue if eval_counts[best_issue] > 0 else "unknown"

    return {
        "siteId": site_id,
        "stillThereCount": counts["still_there"],
        "missingCount": counts["missing"],
        "damagedCount": counts["damaged"],
        "blockedCount": counts["blocked"],
        "totalVotes": total_votes,
        "consensus": consensus,
        "lastVerifiedAt": _iso_or_none(last_verified_at),
        "latestPhotoPath": latest_photo[1] if latest_photo else None,
        "latestPhotoUid": latest_photo[2] if latest_photo else None,
        "latestPhotoUpdatedAt": (
            _iso_or_none(latest_photo[0])
            if latest_photo and latest_photo[0] != epoch
            else None
        ),
        "updatedAt": _iso_or_none(current),
    }
