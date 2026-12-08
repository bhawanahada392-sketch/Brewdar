"""Collect Kota café listings from OpenStreetMap into a reviewable JSON file.

This script does not connect to or write to the Brewdar database. OpenStreetMap
data is available under the Open Database License (ODbL); see the attribution
record included in the output and https://www.openstreetmap.org/copyright.
"""
import argparse
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import time

import requests


BASE_DIR = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = BASE_DIR / "instance" / "osm_kota_cafes.json"
SEARCH_AREAS_FILE = Path(__file__).with_name("kota_search_areas.json")
OVERPASS_URL = os.environ.get("OVERPASS_URL", "https://overpass.private.coffee/api/interpreter")
OVERPASS_FALLBACK_URLS = [
    "https://overpass-api.de/api/interpreter",
    # Public Asia-wide mirror listed by the OSM wiki; useful if the main
    # community instances are temporarily overloaded.
    "https://ovp.dresel.systems/api-as/interpreter",
]
USER_AGENT = "BrewdarCollegeProject/1.0 (Kota café directory; contact: project maintainer)"
OSM_ATTRIBUTION = "\u00a9 OpenStreetMap contributors"
OSM_COPYRIGHT_URL = "https://www.openstreetmap.org/copyright"
ODBL_NAME = "Open Database License (ODbL)"
ODBL_URL = "https://opendatacommons.org/licenses/odbl/1-0/"

LOGGER = logging.getLogger("brewdar.osm_collector")


class OverpassRateLimitError(RuntimeError):
    """Stop the run when an Overpass endpoint asks us to slow down."""


class OverpassUnavailableError(RuntimeError):
    """All configured Overpass instances failed for a request."""


def clean_text(value):
    """Return a trimmed string or None; do not invent missing values."""
    if value is None:
        return None
    value = " ".join(str(value).split())
    return value or None


def first_tag(tags, *keys):
    for key in keys:
        value = clean_text(tags.get(key))
        if value:
            return value
    return None


def load_approved_search_areas(path=SEARCH_AREAS_FILE):
    """Load only the explicit, user-approved OSM area way IDs."""
    document = json.loads(Path(path).read_text(encoding="utf-8"))
    areas = document.get("areas") if isinstance(document, dict) else None
    if not isinstance(areas, list) or not areas:
        raise ValueError("Approved search-area file must contain a non-empty areas list")
    seen = set()
    for area in areas:
        if (not isinstance(area, dict) or area.get("osm_type") != "way"
                or not str(area.get("osm_id", "")).isdigit() or not area.get("name")):
            raise ValueError(f"Invalid approved OSM area entry: {area!r}")
        identity = (area["osm_type"], str(area["osm_id"]))
        if identity in seen:
            raise ValueError(f"Duplicate approved OSM area identity: {identity}")
        seen.add(identity)
        if not isinstance(area.get("expected_tags"), dict):
            raise ValueError(f"Approved area {area['name']} has no expected tag validation")
    return document


def build_query(area):
    """Search one exact approved OSM way polygon, preserving per-area counts."""
    osm_id = str(area.get("osm_id", ""))
    if area.get("osm_type") != "way" or not osm_id.isdigit():
        raise ValueError("Each search area must have a numeric OSM way ID")
    return f"""
[out:json][timeout:90];
way(id:{osm_id})->.scope_way;
.scope_way map_to_area->.scope_area;
.scope_area out count;
(
  .scope_way;
  nwr["amenity"="cafe"](area.scope_area);
  nwr["shop"="coffee"](area.scope_area);
);
out center tags;
"""


def validate_area_response(payload, area):
    """Confirm the source way, its approved tags and a mapped Overpass area exist."""
    elements = payload.get("elements", []) if isinstance(payload, dict) else []
    way_id = str(area["osm_id"])
    way = next((item for item in elements if item.get("type") == "way"
                and str(item.get("id")) == way_id), None)
    if not way:
        raise ValueError(f"Overpass did not return approved source way {way_id}")
    tags = way.get("tags") if isinstance(way.get("tags"), dict) else {}
    for key, value in area["expected_tags"].items():
        if tags.get(key) != value:
            raise ValueError(
                f"OSM way {way_id} ({area['name']}) tag mismatch: expected {key}={value!r}, "
                f"received {tags.get(key)!r}"
            )
    area_count = next((item for item in elements if item.get("type") == "count"), None)
    count_tags = area_count.get("tags", {}) if isinstance(area_count, dict) else {}
    try:
        mapped_area_count = int(count_tags.get("total", 0))
    except (TypeError, ValueError):
        mapped_area_count = 0
    if mapped_area_count < 1:
        raise ValueError(f"Overpass could not resolve way {way_id} ({area['name']}) to a query area")


def request_overpass(query, session=requests):
    """Try public instances sequentially after transient server failures.

    A 429 is never retried or routed to another server, since that could bypass
    an operator's rate limit. Each endpoint receives at most one query per area.
    """
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    endpoints = [OVERPASS_URL]
    endpoints.extend(endpoint for endpoint in OVERPASS_FALLBACK_URLS if endpoint not in endpoints)
    failures = []
    for index, endpoint in enumerate(endpoints):
        if index:
            LOGGER.warning("Trying the alternate Overpass instance after a temporary server failure")
            time.sleep(5)
        try:
            response = session.post(
                endpoint,
                data={"data": query},
                headers=headers,
                timeout=(15, 120),
            )
            if response.status_code == 429:
                retry_after = response.headers.get("Retry-After")
                raise OverpassRateLimitError(
                    "Overpass rate limit reached (HTTP 429). Stop requests and retry later"
                    + (f"; server asks you to wait {retry_after} seconds." if retry_after else ".")
                )
            if response.status_code >= 500:
                failures.append(f"{endpoint}: HTTP {response.status_code}")
                LOGGER.warning("Overpass instance returned HTTP %s", response.status_code)
                continue
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict) or not isinstance(payload.get("elements"), list):
                raise ValueError("Overpass response did not contain an elements list")
            if payload.get("remark"):
                raise RuntimeError(f"Overpass reported: {payload['remark']}")
            return payload
        except RuntimeError:
            raise
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else None
            if status is not None and status < 500:
                raise RuntimeError(f"Overpass rejected the query (HTTP {status}): {exc}") from exc
            failures.append(f"{endpoint}: {exc}")
            LOGGER.warning("Overpass HTTP error: %s", exc)
        except (requests.RequestException, ValueError) as exc:
            failures.append(f"{endpoint}: {exc}")
            LOGGER.warning("Overpass request failed: %s", exc)
    raise OverpassUnavailableError("All Overpass endpoints failed: " + "; ".join(failures))


def normalize_element(element, area, collected_at):
    """Convert one OSM node, way, or relation without guessing absent fields."""
    osm_type = element.get("type")
    osm_id = element.get("id")
    if osm_type not in {"node", "way", "relation"} or not isinstance(osm_id, int):
        return None
    tags = element.get("tags")
    if not isinstance(tags, dict):
        tags = {}

    coordinates = element if osm_type == "node" else element.get("center", {})
    if not isinstance(coordinates, dict):
        coordinates = {}
    lat = coordinates.get("lat")
    lon = coordinates.get("lon")
    try:
        lat = float(lat) if lat is not None else None
        lon = float(lon) if lon is not None else None
    except (TypeError, ValueError):
        lat = lon = None
    if lat is not None and not -90 <= lat <= 90:
        lat = None
    if lon is not None and not -180 <= lon <= 180:
        lon = None

    image_refs = []
    for tag_name in ("image", "wikimedia_commons"):
        value = first_tag(tags, tag_name)
        if value:
            image_refs.append({"tag": tag_name, "value": value})

    return {
        "osm_type": osm_type,
        "osm_id": str(osm_id),
        "name": first_tag(tags, "name", "name:en"),
        "address": first_tag(tags, "addr:full") or ", ".join(
            part for part in (
                first_tag(tags, "addr:housenumber"),
                first_tag(tags, "addr:street"),
                first_tag(tags, "addr:suburb", "addr:neighbourhood", "addr:quarter"),
                first_tag(tags, "addr:city"),
                first_tag(tags, "addr:postcode"),
            ) if part
        ) or None,
        "area": first_tag(tags, "addr:suburb", "addr:neighbourhood", "addr:quarter"),
        "latitude": lat,
        "longitude": lon,
        "phone": first_tag(tags, "contact:phone", "phone"),
        "website": first_tag(tags, "contact:website", "website", "url"),
        "opening_hours": first_tag(tags, "opening_hours"),
        "email": first_tag(tags, "contact:email", "email"),
        "cuisine": first_tag(tags, "cuisine"),
        "existing_image_refs": image_refs,
        "osm_url": f"https://www.openstreetmap.org/{osm_type}/{osm_id}",
        "osm_tags": tags,
        "search_areas": [{
            "name": area["name"],
            "osm_type": area["osm_type"],
            "osm_id": str(area["osm_id"]),
            "group": area["group"],
            "source_url": f"https://www.openstreetmap.org/{area['osm_type']}/{area['osm_id']}",
        }],
        "data_collection_date": collected_at,
    }


def collect_records(payload, area, collected_at):
    """Normalize one area's café objects; overlapping-area merges happen in main."""
    records_by_identity = {}
    for element in payload["elements"]:
        if element.get("type") in {"area", "count"}:
            continue
        if element.get("type") == "way" and str(element.get("id")) == str(area["osm_id"]):
            continue
        record = normalize_element(element, area, collected_at)
        if not record:
            LOGGER.warning("Skipping malformed OSM element: %r", element.get("id"))
            continue
        key = (record["osm_type"], record["osm_id"])
        if key in records_by_identity:
            LOGGER.info("Skipped duplicate OSM identity %s/%s", *key)
            continue
        records_by_identity[key] = record
    return sorted(records_by_identity.values(), key=lambda record: (
        (record["name"] or "").casefold(), record["osm_type"], record["osm_id"]
    ))


def write_output(records, output_path, scope, area_reports, raw_record_count, collected_at):
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    report = {
        "unique_cafes": len(records),
        "raw_area_results": raw_record_count,
        "duplicates_merged_across_areas": max(0, raw_record_count - len(records)),
        "cafes_with_names": sum(bool(record.get("name")) for record in records),
        "cafes_with_coordinates": sum(
            record.get("latitude") is not None and record.get("longitude") is not None
            for record in records
        ),
        "cafes_with_addresses": sum(bool(record.get("address")) for record in records),
        "cafes_with_photo_candidates": sum(bool(record.get("photo_candidates")) for record in records),
        "verified_photographs": sum(
            candidate.get("match_status") == "verified"
            for record in records for candidate in record.get("photo_candidates", [])
        ),
        "unverified_photographs": sum(
            candidate.get("match_status") != "verified"
            for record in records for candidate in record.get("photo_candidates", [])
        ),
        "successful_areas": sum(item["status"] == "success" for item in area_reports),
        "failed_areas": sum(item["status"] == "failed" for item in area_reports),
        "not_attempted_areas": sum(item["status"] == "not_attempted" for item in area_reports),
        "areas": area_reports,
        "limitations": [
            "This is the user-approved collection footprint of named OSM land-use polygons, not an official Kota municipal boundary.",
            "OSM café listings and tags may be incomplete; zero results in an area do not prove no cafés exist there.",
            "Photograph search candidates remain unverified until a person checks identity, licence and attribution.",
        ],
    }
    document = {
        "metadata": {
            "source": "OpenStreetMap Overpass API",
            "area": "Approved Kota urban/locality feature footprint, Kota, Rajasthan, India",
            "coverage_scope": scope,
            "collected_at": collected_at,
            "attribution": OSM_ATTRIBUTION,
            "copyright_url": OSM_COPYRIGHT_URL,
            "database_licence": ODBL_NAME,
            "licence_url": ODBL_URL,
            "notice": "OpenStreetMap data is available under the ODbL. Attribute OpenStreetMap contributors and review ODbL obligations before redistributing derived datasets.",
        },
        "collection_report": report,
        "cafes": records,
    }
    with output_path.open("w", encoding="utf-8", newline="\n") as output_file:
        json.dump(document, output_file, ensure_ascii=False, indent=2)
        output_file.write("\n")
    return output_path


def main():
    parser = argparse.ArgumentParser(description="Collect café listings in Kota from OpenStreetMap.")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="JSON output path (default: instance/osm_kota_cafes.json)")
    parser.add_argument("--delay", type=float, default=2.0, help="Minimum delay between area requests (seconds; default: 2)")
    parser.add_argument("--areas", type=Path, default=SEARCH_AREAS_FILE, help="Approved area configuration JSON")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        if args.delay < 0:
            parser.error("--delay cannot be negative")
        if args.delay < 1.0:
            parser.error("--delay must be at least 1 second to respect public Overpass usage")
        scope = load_approved_search_areas(args.areas)
        areas = scope["areas"]
        LOGGER.info("Approved search scope: %s", scope["coverage_description"])
        LOGGER.info("Searching %d exact OSM area polygons; no radius or district query will be used", len(areas))
        collected_at = datetime.now(timezone.utc).isoformat()
        records_by_identity = {}
        area_reports = []
        raw_record_count = 0
        stop_after_rate_limit = False
        stop_after_outages = False
        consecutive_outages = 0
        for index, area in enumerate(areas):
            area_report = {
                "name": area["name"], "osm_type": area["osm_type"],
                "osm_id": str(area["osm_id"]), "group": area["group"],
                "source_url": f"https://www.openstreetmap.org/{area['osm_type']}/{area['osm_id']}",
                "status": "failed", "unique_cafes": 0, "error": None,
            }
            if stop_after_rate_limit:
                area_report["status"] = "not_attempted"
                area_report["error"] = "Not queried after an Overpass HTTP 429 rate limit response."
                area_reports.append(area_report)
                continue
            if stop_after_outages:
                area_report["status"] = "not_attempted"
                area_report["error"] = "Not queried after repeated temporary failures from all configured Overpass instances."
                area_reports.append(area_report)
                continue
            if index:
                LOGGER.info("Waiting %.1f seconds before next approved area", args.delay)
                time.sleep(args.delay)
            LOGGER.info("Searching %s (%s/%s)", area["name"], index + 1, len(areas))
            try:
                payload = request_overpass(build_query(area))
                validate_area_response(payload, area)
                area_records = collect_records(payload, area, collected_at)
                raw_record_count += len(area_records)
                area_report["unique_cafes"] = len(area_records)
                area_report["status"] = "success"
                area_report["error"] = None
                consecutive_outages = 0
                for record in area_records:
                    identity = (record["osm_type"], record["osm_id"])
                    existing = records_by_identity.get(identity)
                    if existing:
                        existing["search_areas"].extend(record["search_areas"])
                        for field, value in record.items():
                            if field not in {"search_areas", "photo_candidates"} and not existing.get(field) and value:
                                existing[field] = value
                    else:
                        records_by_identity[identity] = record
                LOGGER.info("%s: %d café record(s)", area["name"], len(area_records))
            except OverpassRateLimitError as exc:
                area_report["error"] = str(exc)
                stop_after_rate_limit = True
                LOGGER.error("Rate limited; stopping further API calls: %s", exc)
            except OverpassUnavailableError as exc:
                area_report["error"] = str(exc)
                consecutive_outages += 1
                LOGGER.error("Area %s failed because all endpoints are unavailable: %s", area["name"], exc)
                if consecutive_outages >= 2:
                    stop_after_outages = True
                    LOGGER.error("Stopping after two consecutive area outages to avoid overloading public endpoints")
            except (RuntimeError, ValueError, OSError) as exc:
                area_report["error"] = str(exc)
                LOGGER.error("Area %s failed: %s", area["name"], exc)
            area_reports.append(area_report)

        records = sorted(records_by_identity.values(), key=lambda record: (
            (record["name"] or "").casefold(), record["osm_type"], record["osm_id"]
        ))
        output_path = write_output(
            records, args.output, scope, area_reports, raw_record_count, collected_at
        )
    except (RuntimeError, ValueError, OSError, json.JSONDecodeError) as exc:
        LOGGER.error("Collection stopped without importing records: %s", exc)
        return 1

    LOGGER.info("Collected %d unique café listings from %d successful area(s); %d area(s) failed and %d were not attempted",
                len(records), sum(item["status"] == "success" for item in area_reports),
                sum(item["status"] == "failed" for item in area_reports),
                sum(item["status"] == "not_attempted" for item in area_reports))
    LOGGER.info("Saved reviewable JSON to %s", output_path)
    LOGGER.info("OSM data attribution: %s (%s)", OSM_ATTRIBUTION, OSM_COPYRIGHT_URL)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
