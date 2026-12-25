# BikeSpotNYC Cloud Project Instructions

## 1. Project Identity & Companion Mobile Repo
- **Repo:** `sokoloff06/bikespotnyc-cloud` (`/Users/homac/bikespotnyc-cloud`)
- **Firebase Project:** `bikespot-nyc` (`.firebaserc`)
- **Cloud Storage Bucket:** `bikespot-nyc.firebasestorage.app`
- **Companion Mobile Repo:** `sokoloff06/bikespotnyc` (`/Users/homac/bikespotnyc`), opened as a sibling workspace folder. **Never** symlink `bikespotnyc-cloud` inside `/Users/homac/bikespotnyc` (pollutes `dart analyze` / `flutter test` and crosses sandbox boundaries).
- **Source of Truth for Product & Specs:** The product roadmap (`/Users/homac/bikespotnyc/docs/roadmap.md`), feature specs (`/Users/homac/bikespotnyc/docs/specs/*.md`), and Firebase Remote Config template (`/Users/homac/bikespotnyc/remoteconfig.template.json`) live in `/Users/homac/bikespotnyc`.

## 2. Live Production Architecture
- **Cloud Functions (`functions/main.py`, Python 3.13 v2, `firebase-functions~=0.7.0`, `us-central1`, deps in `functions/requirements.txt`):**
  - `fetch_nyc_open_data_daily` (`scheduled`, `every day 09:00`, `timeout_sec=540`, `max_instances=1`, `1024` MB): paginates NYC Open Data `592z-n7dk.{json,geojson}` (`$limit=5000`) and uploads `files/bike_spots.json` and `files/bike_spots.geojson` to `bikespot-nyc.firebasestorage.app`.
  - `fetch_secure_parking_daily` (`scheduled`, `every day 09:30`, `timeout_sec=540`, `max_instances=1`, `512` MB, ETL in `functions/secure_parking_etl.py`, curated manifest in `functions/curated_secure_hubs.json`): merges curated Oonee pods (`enclosed_pod`), NYC DOT/JCDecaux Bicycle Parking Shelters `dimy-qyej.geojson` (`covered_shelter`), and active DCWP `w7w3-xahh.json` `"Garage & Parking Lot"` rows with `Bicycle Capacity > 0` (`staffed_garage`, NYC Planning Labs GeoSearch fallback cached privately at `internal/secure_parking_geocode_cache.json`) into `files/secure_parking.geojson`.
  - `fetch_nyc_311_tickets_daily` (`scheduled`, `every day 09:45`, `timeout_sec=300`, `max_instances=1`, `256` MB, ETL in `functions/nyc_311_etl.py`): fetches open NYC Open Data `erm2-nwe9.json` `DOT` `"Bike Rack"` tickets (180-day window, NYC bbox validated) and uploads `files/nyc_311_tickets.json`.
  - `on_spot_vote_written` (`firestore` trigger on `spot_reports/{siteId}/votes/{uid}`, `256` MB, helper in `functions/crowd_aggregation.py`): recomputes `spot_summaries/{siteId}` (counts, 180-day consensus, `lastVerifiedAt`, newest non-hidden photo).
  - `on_photo_flag_created` (`firestore` trigger on `photo_flags/{photoKey}/flags/{uid}`, `256` MB): immediately sets `photoHidden=True`, deletes `spot_photos/{siteId}/{photoUid}.jpg`, and recomputes `spot_summaries/{siteId}` (App Store Guideline `1.2`).
  - `get_bike_data_url` (`https`, `256` MB, `?format=json|geojson`): returns `{"url": ...}` for `files/bike_spots.<format>`.
  - `count_bike_spots` (`https`, `256` MB, `?format=json|geojson`): returns `{"count": N}` from `files/bike_spots.<format>`.
  - `debug_fetch_data`: guarded by `FUNCTIONS_EMULATOR == "true"` (never deployed to production).
- **Cloud Storage Rules (`storage.rules`):** Allows public `read` (`allow write: if false;`) on `/files/bike_spots.json`, `/files/bike_spots.geojson`, `/files/secure_parking.geojson`, and `/files/nyc_311_tickets.json` in bucket `bikespot-nyc.firebasestorage.app`; allows public `read` and auth-owner `write`/`delete` (`<= 2 MiB`, `image/jpeg`, `fileName == request.auth.uid + '.jpg'`) on `/spot_photos/{siteId}/{fileName}`; explicit `allow read, write: if false;` deny-all fallback on `/{allPaths=**}` (keeping `internal/secure_parking_geocode_cache.json` private).
- **Cloud Firestore (`firestore.rules`, `firestore.indexes.json` — `P2.8` on `develop`, pending live provisioning approval):** Configured for Anonymous Auth + App Check crowd verification (`spot_reports/{siteId}/votes/{uid}`, public single-doc `get`-only `spot_summaries/{siteId}`, and create-only `photo_flags/{photoKey}/flags/{uid}` with explicit deny-all fallback). Always delegate `firestore.rules` edits to the `firestore-rules-author` subagent.
- **Firebase Hosting (`hosting/public/`, configured in `firebase.json`):** Deployed live on `bikespot-nyc` serving `bikespot.visokolov.com` (Cloudflare DNS-only) and `bikespot-nyc.web.app` for `P2.10` Native Deep Linking:
  - Serves `/.well-known/apple-app-site-association` and `/.well-known/assetlinks.json` (`Content-Type: application/json`, `Cache-Control: public, max-age=3600`).
  - Rewrites `/spot/**`, `/map`, `/map/**`, `/destination`, `/search`, and `/saved` to `/index.html` store-fallback landing page.

## 3. Planned Backend Work
Specs live in `/Users/homac/bikespotnyc/docs/specs/`:
- **`P2.6` (`DEV-P2-5`) — Secure & Covered Parking Layer (`/Users/homac/bikespotnyc/docs/specs/secure-parking-layer.md`):** Scheduled ETL ingesting NYC DOT / JCDecaux Bicycle Parking Shelters, DCWP `w7w3-xahh` active garages (geocoded & cached by `license_nbr`), and curated Oonee pods / future Tranzito hubs to upload `/files/secure_parking.geojson`, plus adding a public read-only rule for `/files/secure_parking.geojson` in `storage.rules`.
- **`P2.8` (`DEV-P2-7`, Later) — Crowd Verification:** Transactional Firestore + Firebase Storage + App Check backend (author `firestore.rules` via `firestore-rules-author`).

## 4. Deployment, Verification & Gitflow Rules
- **Scoped Deploys:** Always pass `--only functions`, `--only storage`, or `--only hosting` with `--project bikespot-nyc`. Validate security rules with `firebase_validate_security_rules` and run `--dry-run` before deploying live (with user approval).
- **Post-Deploy Storage Rules Check:** After any `storage.rules` deploy, verify `HTTP/2 200` on allowed `/files/*.geojson` / `/files/*.json` metadata endpoints and `HTTP/2 403` on unallowed paths via `https://firebasestorage.googleapis.com/v0/b/bikespot-nyc.firebasestorage.app/o/...`.
- **Gitflow & Worktree Isolation:** Use `feature/*` / `fix/*` -> `develop` -> `main`. Never edit, commit, or switch branches inside `/Users/homac/bikespotnyc-cloud`; perform work inside an isolated worktree (`/tmp/bikespotnyc-cloud-wt-<slug>` off `origin/develop`).
- **No CI Auto-Deploy:** No GitHub Actions auto-deploy workflows exist in this repository; deployments are explicit Firebase CLI runs.
- **Explicit Staging & Secret Hygiene:** Always stage exact file paths (`git -C <wt-dir> add <files...>`). Never use `git add .`, `git add -A`, `git add -u`, or `git commit -a`. Never read, print, log, or commit `.env*`, service account keys, or credentials.
