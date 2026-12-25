# Welcome to Cloud Functions for Firebase for Python!
# To get started, simply uncomment the below code or create your own.
# Deploy with `firebase deploy`
import os

from firebase_functions import https_fn, scheduler_fn, firestore_fn, options
from firebase_admin import storage, firestore
# from firebase_functions.options import set_global_options
from firebase_admin import initialize_app
import requests
import json
import tempfile
import crowd_aggregation
import nyc_311_etl
import secure_parking_etl

# For cost control, you can set the maximum number of containers that can be
# running at the same time. This helps mitigate the impact of unexpected
# traffic spikes by instead downgrading performance. This limit is a per-function
# limit. You can override the limit for each function using the max_instances
# parameter in the decorator, e.g. @https_fn.on_request(max_instances=5).
# set_global_options(max_instances=10)

app = initialize_app()

def _fetch_and_upload_data(file_format="json"):
    """
    Core logic to fetch all bike parking data from the NYC Open Data endpoint,
    aggregate it into a single file, and upload it to Cloud Storage.
    Supports both 'json' and 'geojson' formats.

    - Uses the provided app token and paginates through the dataset in batches.
    - This approach is optimized for client-side costs, allowing the app to
      download all data in a single request.
    """

    base_url = f"https://data.cityofnewyork.us/resource/592z-n7dk.{file_format}"
    app_token = "hu9BzKjWNPK6cyPCojkogHuJc"
    limit = 5000  # We can use a larger limit as we are not writing to DB in the loop
    offset = 0
    all_records = []
    all_features = []

    # Check if running in the emulator and limit data for local testing
    is_emulator = os.environ.get("FUNCTIONS_EMULATOR") == "true"
    max_pages_in_emulator = 2  # Fetch 2 pages (e.g., 10,000 records) in emulator

    while True:
        params = {
            "$$app_token": app_token,
            "$limit": limit,
            "$offset": offset,
        }
        print(f"Fetching ${file_format} records from offset {offset}...")

        try:
            resp = requests.get(base_url, params=params, timeout=60)
            resp.raise_for_status()
            records = resp.json()
        except Exception as e:
            print(f"Error fetching data at offset {offset}: {e}")
            break  # Stop processing on fetch error

        if file_format == "geojson":
            # For GeoJSON, we aggregate the 'features' array from each paginated response
            # The loop should terminate if the response is not a dictionary or if the 'features' list is empty.
            if not isinstance(records, dict) or "features" not in records or not records["features"]:
                print("No more GeoJSON features found or unexpected payload. Finishing.")
                break
            else:
                all_features.extend(records["features"])
        else:
            # For JSON, the response is a list of records.
            # The loop should terminate if the response is not a list or if the list is empty.
            if not isinstance(records, list) or not records:
                print("No more JSON records found or unexpected payload. Finishing.")
                break
            all_records.extend(records)

        # In emulator mode, stop after a few pages to avoid the payload size limit
        if is_emulator and (offset / limit) >= (max_pages_in_emulator - 1):
            print("Emulator mode: Limiting fetch to a smaller dataset.")
            break

        offset += limit
    if (file_format == "json" and not all_records) or \
       (file_format == "geojson" and not all_features):
        print("No records were fetched. Aborting file upload.")
        return

    if file_format == "geojson":
        # Reconstruct the final FeatureCollection
        final_data = {"type": "FeatureCollection", "features": all_features}
        record_count = len(all_features)
    else:
        final_data = all_records
        record_count = len(all_records)

    print(f"Total records fetched for {file_format}: {record_count}. Preparing to upload to Cloud Storage.")

    try:
        blob = getBlob(f"files/bike_spots.{file_format}")
        content_type = "application/geo+json" if file_format == "geojson" else "application/json"

        # Use a temporary file to handle large data, which is more memory-efficient
        # and avoids payload size limits in the local emulator.
        with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=f".{file_format}") as tmp:
            json.dump(final_data, tmp)
            tmp_path = tmp.name
        
        print(f"Temporary file created at {tmp_path}. Uploading to Cloud Storage...")

        # Upload from the temporary file
        blob.upload_from_filename(tmp_path, content_type=content_type)

        # The public URL is available if the object is public (via bucket IAM policy).
        print(f"Successfully uploaded data to {blob.public_url}")

    except Exception as e:
        print(f"Error uploading to Cloud Storage: {e}")
    finally:
        # Clean up the temporary file
        if 'tmp_path' in locals() and os.path.exists(tmp_path):
            os.remove(tmp_path)

@scheduler_fn.on_schedule(
    schedule="every day 09:00",
    timeout_sec=540,
    max_instances=1,
    memory=options.MemoryOption.GB_1, # Increased memory for in-memory aggregation
)
def fetch_nyc_open_data_daily(event: scheduler_fn.ScheduledEvent) -> None:
    """
    A scheduled function that triggers the data fetch and upload process.
    """
    print("Scheduled data fetch triggered for JSON format.")
    _fetch_and_upload_data(file_format="json")

    print("Scheduled data fetch triggered for GeoJSON format.")
    _fetch_and_upload_data(file_format="geojson")


def _fetch_and_upload_secure_parking_data() -> None:
    """Fetches NYC secure & covered bike parking sources and uploads GeoJSON."""
    cache_path = "internal/secure_parking_geocode_cache.json"
    cache: dict = {}
    try:
        cache_blob = getBlob(cache_path)
        if cache_blob.exists():
            loaded = json.loads(cache_blob.download_as_string())
            if isinstance(loaded, dict):
                cache = loaded
    except Exception as e:
        print(f"Warning: could not load geocode cache ({e}); starting empty.")

    feature_collection, cache_dirty = secure_parking_etl.build_secure_parking_geojson(
        app_token=secure_parking_etl.DEFAULT_APP_TOKEN,
        geocode_cache=cache,
    )

    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".geojson") as tmp:
            json.dump(feature_collection, tmp, separators=(",", ":"))
            tmp_path = tmp.name

        blob = getBlob("files/secure_parking.geojson")
        blob.upload_from_filename(tmp_path, content_type="application/geo+json")
        print(
            f"Uploaded {len(feature_collection['features'])} secure parking features to {blob.public_url}"
        )
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)

    if cache_dirty:
        cache_tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".json") as tmp:
                json.dump(cache, tmp)
                cache_tmp_path = tmp.name
            getBlob(cache_path).upload_from_filename(
                cache_tmp_path, content_type="application/json"
            )
            print(f"Updated private geocode cache with {len(cache)} entries.")
        finally:
            if cache_tmp_path and os.path.exists(cache_tmp_path):
                os.remove(cache_tmp_path)


@scheduler_fn.on_schedule(
    schedule="every day 09:30",
    timeout_sec=540,
    max_instances=1,
    memory=options.MemoryOption.MB_512,
)
def fetch_secure_parking_daily(event: scheduler_fn.ScheduledEvent) -> None:
    """Scheduled daily ETL uploading /files/secure_parking.geojson."""
    print("Scheduled secure parking fetch triggered.")
    _fetch_and_upload_secure_parking_data()


def _recompute_spot_summary(site_id: str) -> None:
    """Recomputes and writes spot_summaries/{site_id} from all votes."""
    db = firestore.client()
    votes_ref = (
        db.collection("spot_reports").document(site_id).collection("votes")
    )
    votes = []
    for doc in votes_ref.stream():
        data = doc.to_dict() or {}
        data.setdefault("uid", doc.id)
        votes.append(data)

    summary_ref = db.collection("spot_summaries").document(site_id)
    if not votes:
        summary_ref.delete()
        print(f"Deleted empty spot summary for {site_id}.")
        return

    summary = crowd_aggregation.compute_spot_summary(site_id, votes)
    summary_ref.set(summary)
    print(
        f"Updated spot summary for {site_id}: consensus={summary['consensus']}, "
        f"totalVotes={summary['totalVotes']}."
    )


def _fetch_and_upload_nyc_311_tickets() -> None:
    """Fetches open NYC 311 DOT Bike Rack tickets and uploads JSON cache."""
    payload = nyc_311_etl.fetch_open_nyc_311_bike_rack_tickets(
        app_token=nyc_311_etl.DEFAULT_APP_TOKEN,
    )
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", delete=False, suffix=".json"
        ) as tmp:
            json.dump(payload, tmp, separators=(",", ":"))
            tmp_path = tmp.name

        blob = getBlob("files/nyc_311_tickets.json")
        blob.upload_from_filename(tmp_path, content_type="application/json")
        print(
            f"Uploaded {payload['count']} open NYC 311 DOT bike rack tickets to {blob.public_url}"
        )
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)


@scheduler_fn.on_schedule(
    schedule="every day 09:45",
    timeout_sec=300,
    max_instances=1,
    memory=options.MemoryOption.MB_256,
)
def fetch_nyc_311_tickets_daily(event: scheduler_fn.ScheduledEvent) -> None:
    """Scheduled daily ETL uploading /files/nyc_311_tickets.json."""
    print("Scheduled NYC 311 DOT bike rack ticket fetch triggered.")
    _fetch_and_upload_nyc_311_tickets()


@firestore_fn.on_document_written(
    document="spot_reports/{siteId}/votes/{uid}",
    memory=options.MemoryOption.MB_256,
)
def on_spot_vote_written(
    event: firestore_fn.Event[
        firestore_fn.Change[firestore_fn.DocumentSnapshot | None]
    ],
) -> None:
    """Recomputes aggregated spot summary whenever a user vote changes."""
    site_id = event.params.get("siteId", "").strip()
    if not site_id:
        print("Warning: on_spot_vote_written missing siteId param.")
        return
    _recompute_spot_summary(site_id)


@firestore_fn.on_document_created(
    document="photo_flags/{photoKey}/flags/{uid}",
    memory=options.MemoryOption.MB_256,
)
def on_photo_flag_created(
    event: firestore_fn.Event[firestore_fn.DocumentSnapshot | None],
) -> None:
    """Immediately hides & deletes a flagged UGC rack photo (Guideline 1.2)."""
    snapshot = event.data
    if snapshot is None:
        return
    flag_data = snapshot.to_dict() or {}
    site_id = str(flag_data.get("siteId", "")).strip()
    photo_uid = str(flag_data.get("photoUid", "")).strip()
    if not site_id or not photo_uid:
        print("Warning: on_photo_flag_created missing siteId or photoUid.")
        return

    db = firestore.client()
    vote_ref = (
        db.collection("spot_reports")
        .document(site_id)
        .collection("votes")
        .document(photo_uid)
    )
    vote_doc = vote_ref.get()
    if vote_doc.exists:
        vote_ref.set({"photoHidden": True}, merge=True)
        print(f"Marked photoHidden=True on spot_reports/{site_id}/votes/{photo_uid}.")

    blob_path = f"spot_photos/{site_id}/{photo_uid}.jpg"
    try:
        blob = getBlob(blob_path)
        if blob.exists():
            blob.delete()
            print(f"Deleted flagged photo blob {blob_path}.")
    except Exception as exc:
        print(f"Warning: failed to delete flagged photo blob {blob_path}: {exc}")

    _recompute_spot_summary(site_id)


# This is a helper function for easy debugging in the emulator.
# It's a good practice to wrap it in an emulator check so it doesn't deploy.
if os.environ.get("FUNCTIONS_EMULATOR") == "true":
    # Global flag to ensure the debugger is initialized only once per process.
    _debugger_initialized = False

    @https_fn.on_request()
    def debug_fetch_data(req: https_fn.Request) -> https_fn.Response:
        """HTTP-triggered wrapper to run the data fetch for debugging."""
        import debugpy
        global _debugger_initialized

        # Initialize the debugger only on the first run of this function in the process.
        if not _debugger_initialized:
            _debugger_initialized = True
            print("Debugger active. Waiting for client to attach on port 5678...")
            # Using 0.0.0.0 is robust for containerized environments like the emulator.
            debugpy.listen(("0.0.0.0", 5678))
            debugpy.wait_for_client()
            print("Debugger attached.")
        debugpy.breakpoint()
        print("Debug HTTP endpoint triggered. Starting data fetch.")
        _fetch_and_upload_data(file_format="json")
        _fetch_and_upload_data(file_format="geojson")
        return https_fn.Response("Debug fetch process initiated. Check logs for details.")

# Use ?format=json or geojson to make request
@https_fn.on_request()
def get_bike_data_url(req: https_fn.Request) -> https_fn.Response:
    """
    Returns the public download URL for the aggregated bike data JSON file.
    """
    # Determine the requested format, defaulting to 'json' for backward compatibility.
    file_format = req.args.get("format", "json")
    if file_format not in ["json", "geojson"]:
        return https_fn.Response("Invalid format specified. Use 'json' or 'geojson'.", status=400)

    try:
        file_path = f"files/bike_spots.{file_format}"
        blob = getBlob(file_path)
        if not blob.exists():
            return https_fn.Response(f"Bike data file '{file_path}' not found. It may not have been generated yet.", status=404)
        
        response_data = {"url": blob.public_url}
        return https_fn.Response(json.dumps(response_data), mimetype="application/json")
    except Exception as e:
        print(f"Error getting blob URL: {e}")
        return https_fn.Response(f"Error getting blob URL: {e}", status=500)

def getBlob(file_path: str):
    """
    Gets a reference to a blob in Cloud Storage from a given file path.
    """
    storage_bucket_name = 'bikespot-nyc.firebasestorage.app'
    bucket = storage.bucket(storage_bucket_name)
    blob = bucket.blob(file_path)
    return blob

# Use ?format=json or geojson to make request
@https_fn.on_request()
def count_bike_spots(req: https_fn.Request) -> https_fn.Response:
    """
    Counts the total number of bike parking spots from the aggregated data file
    in Cloud Storage. Supports both 'json' and 'geojson' formats via a query parameter.
    """
    # Determine the requested format, defaulting to 'json'.
    file_format = req.args.get("format", "json")
    if file_format not in ["json", "geojson"]:
        return https_fn.Response("Invalid format specified. Use 'json' or 'geojson'.", status=400)

    try:
        file_path = f"files/bike_spots.{file_format}"
        blob = getBlob(file_path)
        if not blob.exists():
            return https_fn.Response(f"Bike data file '{file_path}' not found. It may not have been generated yet.", status=404)

        # Download the contents of the blob as a string and parse it as JSON
        data = json.loads(blob.download_as_string())

        spot_count = 0
        if file_format == "geojson":
            # For GeoJSON, the count is the number of features in the FeatureCollection
            if isinstance(data, dict) and "features" in data:
                spot_count = len(data["features"])
        else:
            # For JSON, the data is a list of records, so the count is its length
            if isinstance(data, list):
                spot_count = len(data)

        response_data = {"count": spot_count}
        return https_fn.Response(json.dumps(response_data), mimetype="application/json")
    except Exception as e:
        print(f"Error counting bike spots: {e}")
        return https_fn.Response(f"Error processing bike data: {e}", status=500)