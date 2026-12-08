"""Collect review-only café candidates from Overture and IndiaRestros.

This complements collect_osm_cafes.py. It always clips candidates against the
exact, approved OSM polygons; the bounding box is only a coarse Overture read
filter. It never connects to MySQL.
"""
import argparse
from datetime import datetime, timezone
from difflib import SequenceMatcher
import json
import logging
import math
import os
from pathlib import Path
import re
import time
import unicodedata

import requests


BASE_DIR = Path(__file__).resolve().parents[1]
DEFAULT_AREAS = Path(__file__).with_name("kota_search_areas.json")
DEFAULT_OSM_INPUT = BASE_DIR / "instance" / "osm_kota_cafes.json"
OVERPASS_URLS = (
    os.environ.get("OVERPASS_URL", "https://overpass.private.coffee/api/interpreter"),
    "https://overpass-api.de/api/interpreter",
    "https://ovp.dresel.systems/api-as/interpreter",
)
INDIARESTROS_API = "https://indiarestros.com/api/v1"
OVERTURE_CATALOG = "https://stac.overturemaps.org/catalog.json"
COMMON_HEADERS = {
    "User-Agent": "BrewdarCollegeProject/1.0 (Kota approved-area café discovery)",
    "Accept": "application/json",
}
LOGGER = logging.getLogger("brewdar.external_cafe_collector")


def clean_text(value):
    if value is None:
        return None
    value = " ".join(str(value).split())
    return value or None


def normalized(value):
    value = unicodedata.normalize("NFKD", clean_text(value) or "")
    value = "".join(char for char in value if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", " ", value.casefold()).strip()


def json_safe(value):
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    if isinstance(value, (datetime,)):
        return value.isoformat()
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def without_indiarestros_image_fields(value):
    """Keep source provenance but discard representative API photo URLs."""
    if isinstance(value, dict):
        return {str(key): without_indiarestros_image_fields(item)
                for key, item in value.items() if str(key).casefold() not in {"photo", "photos"}}
    if isinstance(value, list):
        return [without_indiarestros_image_fields(item) for item in value]
    return value


def load_scope(path):
    scope = json.loads(Path(path).read_text(encoding="utf-8"))
    areas = scope.get("areas") if isinstance(scope, dict) else None
    if not areas:
        raise ValueError("Approved search areas file has no areas")
    for area in areas:
        if area.get("osm_type") != "way" or not str(area.get("osm_id", "")).isdigit():
            raise ValueError("Only the approved numeric OSM way polygons can be queried")
        if not isinstance(area.get("expected_tags"), dict):
            raise ValueError(f"Area {area.get('name')} is missing tag validation")
    return scope


def fetch_approved_polygons(scope, session=requests):
    """Fetch geometry only for the 12 approved way IDs; no POI tags are queried."""
    selectors = "".join(f"way({area['osm_id']});" for area in scope["areas"])
    query = f"[out:json][timeout:90];({selectors});out geom tags;"
    failures = []
    endpoints = list(dict.fromkeys(OVERPASS_URLS))
    for index, endpoint in enumerate(endpoints):
        if index:
            LOGGER.warning("Trying the next Overpass endpoint after a temporary geometry-fetch failure")
            time.sleep(5)
        try:
            response = session.post(endpoint, data={"data": query},
                                    headers=COMMON_HEADERS, timeout=(15, 120))
            if response.status_code == 429:
                raise RuntimeError("Overpass rate limit (HTTP 429); stopping without trying another endpoint")
            if response.status_code >= 500:
                failures.append(f"HTTP {response.status_code}")
                continue
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict) or payload.get("remark") or not isinstance(payload.get("elements"), list):
                raise ValueError("Overpass returned an invalid geometry response")
            by_id = {str(item.get("id")): item for item in payload["elements"]
                     if item.get("type") == "way"}
            features = []
            for area in scope["areas"]:
                osm_id = str(area["osm_id"])
                item = by_id.get(osm_id)
                if not item:
                    raise ValueError(f"Approved OSM way {osm_id} was not returned")
                tags = item.get("tags") or {}
                for key, expected in area["expected_tags"].items():
                    if tags.get(key) != expected:
                        raise ValueError(f"Approved OSM way {osm_id} failed its {key} tag check")
                points = item.get("geometry") or []
                ring = [[point["lon"], point["lat"]] for point in points
                        if "lon" in point and "lat" in point]
                if len(ring) < 4 or ring[0] != ring[-1]:
                    raise ValueError(f"Approved OSM way {osm_id} is not a closed polygon")
                features.append({"area": area, "tags": tags, "ring": ring})
            return features
        except RuntimeError:
            raise
        except (requests.RequestException, ValueError, KeyError) as exc:
            failures.append(type(exc).__name__)
            LOGGER.warning("Approved polygon request failed at endpoint %s (%s)",
                           endpoint, type(exc).__name__)
    raise RuntimeError("Could not retrieve approved OSM polygons: " + ", ".join(failures))


def point_in_ring(longitude, latitude, ring):
    """Ray-cast point containment; no radius or inferred boundary is used."""
    inside = False
    previous = len(ring) - 1
    for index, (x1, y1) in enumerate(ring):
        x2, y2 = ring[previous]
        if ((y1 > latitude) != (y2 > latitude)) and longitude < (x2 - x1) * (latitude - y1) / (y2 - y1) + x1:
            inside = not inside
        previous = index
    return inside


def matching_areas(longitude, latitude, polygons):
    return [polygon["area"] for polygon in polygons
            if point_in_ring(longitude, latitude, polygon["ring"])]


def area_ref(area):
    return {"name": area["name"], "osm_type": area["osm_type"],
            "osm_id": str(area["osm_id"]),
            "source_url": f"https://www.openstreetmap.org/{area['osm_type']}/{area['osm_id']}"}


def safe_url(value):
    value = clean_text(value)
    if not value or len(value) > 500 or not value.startswith("https://"):
        return None
    return value


def get_indiarestros(session, polygons, delay):
    """Query only published locality slugs matching the approved polygon names."""
    last_request = 0.0
    errors = []
    def get(url, params=None):
        nonlocal last_request
        wait = delay - (time.monotonic() - last_request)
        if wait > 0:
            time.sleep(wait)
        response = session.get(url, params=params, headers=COMMON_HEADERS, timeout=(10, 45))
        last_request = time.monotonic()
        if response.status_code == 429:
            raise RuntimeError("IndiaRestros returned HTTP 429; stopped to respect its rate limit")
        if response.status_code >= 500:
            raise requests.HTTPError(f"IndiaRestros HTTP {response.status_code}")
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("IndiaRestros returned an invalid JSON object")
        return payload

    metadata = get(f"{INDIARESTROS_API}/places", {
        "type": "locality", "parent": "city:kota", "limit": 500,
    })
    locality_rows = metadata.get("results", metadata.get("places", []))
    if not isinstance(locality_rows, list):
        raise ValueError("IndiaRestros locality response has no results list")
    by_name = {normalized(row.get("name")): row for row in locality_rows
               if isinstance(row, dict) and row.get("name")}
    selected = []
    unresolved = []
    for polygon in polygons:
        area = polygon["area"]
        row = by_name.get(normalized(area["name"]))
        if row:
            slug = row.get("slug") or str(row.get("id", "")).rsplit(":", 1)[-1]
            if not re.fullmatch(r"[a-z0-9-]+", str(slug)):
                unresolved.append({**area_ref(area), "reason": "invalid locality slug"})
                continue
            selected.append((area, str(slug)))
        else:
            unresolved.append({**area_ref(area),
                               "reason": "IndiaRestros has no exact matching locality entry; not queried"})

    by_identity = {}
    reports = []
    raw_hits = outside = missing_coordinates = 0
    for area, slug in selected:
        offset = 0
        pages = 0
        area_outside = 0
        status = "success"
        try:
            while True:
                payload = get(f"{INDIARESTROS_API}/restaurants", {
                    "city": "kota", "locality": slug, "kind": "cafe",
                    "limit": 50, "offset": offset,
                })
                hits = payload.get("results")
                if not isinstance(hits, list):
                    raise ValueError("IndiaRestros search response has no results list")
                raw_hits += len(hits)
                pages += 1
                for hit in hits:
                    if not isinstance(hit, dict) or hit.get("kind") != "cafe":
                        continue
                    if str(hit.get("city", "")).casefold() != "kota":
                        continue
                    try:
                        latitude, longitude = float(hit.get("lat")), float(hit.get("lon"))
                    except (TypeError, ValueError):
                        missing_coordinates += 1
                        continue
                    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
                        missing_coordinates += 1
                        continue
                    contained = matching_areas(longitude, latitude, polygons)
                    if not contained:
                        outside += 1
                        area_outside += 1
                        continue
                    identity = str(hit.get("id") or "")
                    if not identity:
                        continue
                    record = by_identity.setdefault(identity, {
                        "source_provider": "indiarestros", "source_id": identity,
                        "name": clean_text(hit.get("name")),
                        "address": clean_text(hit.get("address")),
                        "area": clean_text(hit.get("locality")),
                        "latitude": latitude, "longitude": longitude,
                        "phone": clean_text(hit.get("phone")),
                        "website": safe_url(hit.get("website")),
                        "opening_hours": clean_text(hit.get("hours")),
                        "cuisine": ", ".join(hit.get("cuisines") or []) or None,
                        "avg_cost": hit.get("cost_for_two") if isinstance(hit.get("cost_for_two"), (int, float)) else None,
                        "price_band": hit.get("price_band"),
                        "source_confidence": hit.get("confidence"),
                        "source_url": safe_url(hit.get("url")),
                        "source_data": {"search_hit": json_safe(hit), "source_records": [],
                                         "query_localities": [], "matched_search_areas": []},
                    })
                    if slug not in record["source_data"]["query_localities"]:
                        record["source_data"]["query_localities"].append(slug)
                    for match in contained:
                        ref = area_ref(match)
                        if ref not in record["source_data"]["matched_search_areas"]:
                            record["source_data"]["matched_search_areas"].append(ref)
                next_offset = payload.get("next_offset")
                if next_offset is None:
                    break
                offset = int(next_offset)
        except RuntimeError:
            status = "rate_limited"
            reports.append({**area_ref(area), "locality_slug": slug, "status": status,
                            "pages": pages, "unique_candidates": 0})
            raise
        except (requests.RequestException, ValueError, TypeError) as exc:
            status = "failed"
            errors.append({"locality": slug, "error": type(exc).__name__})
        reports.append({**area_ref(area), "locality_slug": slug, "status": status,
                        "pages": pages, "out_of_scope_hits_discarded": area_outside})

    # Full records provide source lineage per listing. Keep the public rate limit.
    for index, record in enumerate(by_identity.values(), start=1):
        try:
            details = get(f"{INDIARESTROS_API}/restaurants/{record['source_id']}")
            if details.get("id") != record["source_id"] or details.get("kind") != "cafe":
                errors.append({"source_id": record["source_id"], "error": "detail identity/kind mismatch"})
                continue
            record["source_confidence"] = (details.get("scores") or {}).get(
                "confidence", record.get("source_confidence"))
            record["source_data"]["detail_record"] = json_safe(details)
            record["source_data"]["source_records"] = json_safe(details.get("sources") or [])
        except RuntimeError:
            errors.append({"source_id": record["source_id"], "error": "HTTP 429; detail lookups stopped"})
            break
        except (requests.RequestException, ValueError) as exc:
            errors.append({"source_id": record["source_id"], "error": type(exc).__name__})
        if index % 50 == 0:
            LOGGER.info("Fetched source provenance for %d/%d IndiaRestros candidates", index, len(by_identity))
    return list(by_identity.values()), {
        "locality_queries": reports, "unresolved_localities": unresolved,
        "raw_hits_checked": raw_hits, "out_of_scope_hits_discarded": outside,
        "hits_without_coordinates_withheld": missing_coordinates,
        "unique_in_scope_records": len(by_identity), "request_errors": errors,
    }


def latest_overture_release(session):
    response = session.get(OVERTURE_CATALOG, headers=COMMON_HEADERS, timeout=(10, 30))
    response.raise_for_status()
    payload = response.json()
    release = payload.get("latest") if isinstance(payload, dict) else None
    if isinstance(release, dict):
        release = release.get("id") or release.get("href")
    if not isinstance(release, str) and isinstance(payload, dict):
        candidates = [link.get("id") for link in payload.get("links", [])
                      if isinstance(link, dict) and isinstance(link.get("id"), str)
                      and re.fullmatch(r"\d{4}-\d{2}-\d{2}\.\d+", link["id"])]
        release = max(candidates) if candidates else None
    if not isinstance(release, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}\.\d+", release):
        raise ValueError("Overture STAC catalog did not identify a current release")
    return release


def get_overture_records(polygons, session=requests):
    """Use DuckDB's public S3 reader and keep exact polygon-contained café points."""
    try:
        import duckdb
    except ImportError as exc:
        raise RuntimeError("DuckDB is required for Overture. Install project requirements first.") from exc
    release = latest_overture_release(session)
    vertices = [point for polygon in polygons for point in polygon["ring"]]
    minlon, maxlon = min(point[0] for point in vertices), max(point[0] for point in vertices)
    minlat, maxlat = min(point[1] for point in vertices), max(point[1] for point in vertices)
    extension_dir = Path(__import__("tempfile").gettempdir()) / "brewdar_duckdb_extensions"
    extension_dir.mkdir(parents=True, exist_ok=True)
    connection = duckdb.connect(":memory:")
    try:
        connection.execute("SET extension_directory=?", [str(extension_dir).replace("\\", "/")])
        for extension in ("httpfs", "spatial"):
            connection.execute(f"INSTALL {extension}")
            connection.execute(f"LOAD {extension}")
        connection.execute("SET s3_region='us-west-2'")
        path = f"s3://overturemaps-us-west-2/release/{release}/theme=places/type=place/*"
        query = f"""
            SELECT id, names.primary, basic_category, taxonomy.primary, taxonomy.hierarchy,
                   confidence, operating_status, sources, addresses, phones, websites,
                   ST_X(geometry), ST_Y(geometry)
            FROM read_parquet('{path}', filename=true, hive_partitioning=1)
            WHERE (lower(basic_category) IN ('cafe', 'coffee_shop')
                   OR lower(taxonomy.primary) IN ('cafe', 'coffee_shop')
                   OR list_contains(taxonomy.hierarchy, 'cafe')
                   OR list_contains(taxonomy.hierarchy, 'coffee_shop')
                   OR list_contains(taxonomy.alternates, 'coffee_shop'))
              AND bbox.xmin BETWEEN {minlon} AND {maxlon}
              AND bbox.ymin BETWEEN {minlat} AND {maxlat}
        """
        rows = connection.execute(query).fetchall()
    finally:
        connection.close()

    records = []
    outside = 0
    for row in rows:
        (source_id, name, basic, primary, hierarchy, confidence, operating_status,
         source_rows, addresses, phones, websites, longitude, latitude) = row
        if longitude is None or latitude is None:
            outside += 1
            continue
        latitude, longitude = float(latitude), float(longitude)
        contained = matching_areas(longitude, latitude, polygons)
        if not contained:
            outside += 1
            continue
        source_rows = json_safe(source_rows or [])
        providers = sorted({str(item.get("provider") or item.get("dataset"))
                            for item in source_rows if isinstance(item, dict)
                            and (item.get("provider") or item.get("dataset"))})
        licences = sorted({str(item.get("license")) for item in source_rows
                           if isinstance(item, dict) and item.get("license")})
        licence_name = ", ".join(licences) or None
        records.append({
            "source_provider": "overture", "source_id": str(source_id),
            "name": clean_text(name), "address": None, "area": None,
            "latitude": latitude, "longitude": longitude,
            "phone": None, "website": None, "opening_hours": None,
            "cuisine": None, "avg_cost": None,
            "source_confidence": confidence,
            "source_url": f"https://explore.overturemaps.org/?id={source_id}",
            "source_data": {
                "release": release, "basic_category": basic, "taxonomy_primary": primary,
                "taxonomy_hierarchy": json_safe(hierarchy), "operating_status": operating_status,
                "addresses": json_safe(addresses), "phones": json_safe(phones),
                "websites": json_safe(websites), "source_records": source_rows,
                "attribution_providers": providers, "licences": licences,
                "matched_search_areas": [area_ref(area) for area in contained],
            },
            "licence_name": licence_name,
            "licence_url": "https://cdla.dev/permissive-2-0/" if licence_name else None,
            "attribution": "Overture Maps Foundation" + (
                f"; upstream providers: {', '.join(providers)}" if providers else ""),
        })
    return records, {"release": release, "bbox_prefilter_candidates": len(rows),
                     "out_of_scope_or_invalid_candidates_discarded": outside,
                     "unique_in_scope_records": len(records)}


def source_ref(record):
    provider = record.get("source_provider")
    source_id = record.get("source_id")
    source_data = record.get("source_data") or {}
    if provider == "osm":
        return {
            "provider": "osm", "source_id": f"{record['osm_type']}/{record['osm_id']}",
            "source_url": record.get("osm_url"),
            "confidence": None, "licence_name": "Open Database License (ODbL)",
            "licence_url": "https://opendatacommons.org/licenses/odbl/1-0/",
            "attribution": "© OpenStreetMap contributors",
            "source_data": {"osm_type": record["osm_type"], "osm_id": record["osm_id"],
                            "osm_tags": record.get("osm_tags"),
                            "search_areas": record.get("search_areas")},
        }
    source_payload = json_safe(source_data)
    if provider == "indiarestros":
        source_payload = without_indiarestros_image_fields(source_payload)
    return {
        "provider": provider, "source_id": str(source_id),
        "source_url": record.get("source_url"),
        "confidence": record.get("source_confidence"),
        "licence_name": record.get("licence_name"),
        "licence_url": record.get("licence_url"),
        "attribution": record.get("attribution"),
        "source_data": source_payload,
    }


def distance_metres(first, second):
    if None in (first.get("latitude"), first.get("longitude"),
                second.get("latitude"), second.get("longitude")):
        return None
    lat1, lat2 = math.radians(first["latitude"]), math.radians(second["latitude"])
    dlat = lat2 - lat1
    dlon = math.radians(second["longitude"] - first["longitude"])
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * 6371000 * math.asin(min(1, math.sqrt(h)))


def deduplicate_records(records):
    """Merge exact source IDs and strong spatial/name matches; flag looser matches."""
    unique = {}
    for record in records:
        ref = source_ref(record)
        key = (ref["provider"], ref["source_id"])
        current = unique.get(key)
        if current is None:
            unique[key] = {**record, "source_records": [ref]}
        else:
            current["source_records"].append(ref)
            for field in ("name", "address", "area", "phone", "website", "opening_hours",
                          "cuisine", "latitude", "longitude"):
                if not current.get(field) and record.get(field):
                    current[field] = record[field]
    unique_records = list(unique.values())
    parents = list(range(len(unique_records)))
    def root(index):
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index
    strong_pairs = []
    possible_pairs = []
    for first in range(len(unique_records)):
        first_name = normalized(unique_records[first].get("name"))
        if not first_name:
            continue
        for second in range(first + 1, len(unique_records)):
            second_name = normalized(unique_records[second].get("name"))
            if not second_name:
                continue
            similarity = SequenceMatcher(None, first_name, second_name).ratio()
            distance = distance_metres(unique_records[first], unique_records[second])
            if similarity >= 0.96 and distance is not None and distance <= 35:
                a, b = root(first), root(second)
                if a != b:
                    parents[b] = a
                strong_pairs.append((first, second, similarity, distance))
            elif similarity >= 0.86 and distance is not None and distance <= 100:
                possible_pairs.append((first, second, similarity, distance))
    groups = {}
    for index, record in enumerate(unique_records):
        groups.setdefault(root(index), []).append(record)
    merged = []
    for group in groups.values():
        base = next((item for item in group if item.get("source_provider") == "indiarestros"), group[0])
        result = dict(base)
        refs = []
        conflicts = {}
        matched_areas = []
        for item in group:
            refs.extend(item.get("source_records", []))
            for area in (item.get("source_data") or {}).get("matched_search_areas", []):
                if area not in matched_areas:
                    matched_areas.append(area)
            for field in ("name", "address", "area", "phone", "website", "opening_hours", "cuisine"):
                value = item.get(field)
                if value and result.get(field) and normalized(value) != normalized(result[field]):
                    conflicts.setdefault(field, [])
                    for variant in (result[field], value):
                        if variant not in conflicts[field]:
                            conflicts[field].append(variant)
                elif value and not result.get(field):
                    result[field] = value
        result["source_records"] = refs
        result["matched_search_areas"] = matched_areas
        result["source_conflicts"] = conflicts
        result["possible_duplicate_review"] = False
        merged.append(result)
    # Lower-confidence pairs are retained as separate pending café records.
    for first, second, similarity, distance in possible_pairs:
        for record in (unique_records[first], unique_records[second]):
            for merged_record in merged:
                if any(ref in merged_record.get("source_records", [])
                       for ref in record.get("source_records", [])):
                    merged_record["possible_duplicate_review"] = True
    review_pairs = [{
        "reason": "Similar names within 100 metres; records were not merged automatically.",
        "first": {"name": unique_records[first].get("name"), "sources": unique_records[first].get("source_records", [])},
        "second": {"name": unique_records[second].get("name"), "sources": unique_records[second].get("source_records", [])},
        "name_similarity": round(similarity, 3), "distance_metres": round(distance, 1),
    } for first, second, similarity, distance in possible_pairs]
    return merged, len(strong_pairs), review_pairs


def normalize_osm_records(document):
    result = []
    for record in document.get("cafes", []) if isinstance(document, dict) else []:
        if not isinstance(record, dict):
            continue
        result.append({
            **record,
            "source_provider": "osm", "source_id": f"{record.get('osm_type')}/{record.get('osm_id')}",
            "source_url": record.get("osm_url"), "source_confidence": None,
            "licence_name": "Open Database License (ODbL)",
            "licence_url": "https://opendatacommons.org/licenses/odbl/1-0/",
            "attribution": "© OpenStreetMap contributors",
            "source_data": {"osm_type": record.get("osm_type"), "osm_id": record.get("osm_id"),
                            "osm_tags": record.get("osm_tags"),
                            "matched_search_areas": record.get("search_areas") or []},
        })
    return result


def main():
    parser = argparse.ArgumentParser(description="Collect Overture and IndiaRestros café candidates within approved Kota OSM polygons.")
    parser.add_argument("--areas", type=Path, default=DEFAULT_AREAS)
    parser.add_argument("--osm-input", type=Path, default=DEFAULT_OSM_INPUT)
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--delay", type=float, default=1.05,
                        help="Seconds between IndiaRestros requests (default 1.05; API maximum is 120/minute)")
    parser.add_argument("--skip-overture", action="store_true")
    parser.add_argument("--skip-indiarestros", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.delay < 1.0:
        parser.error("--delay must be at least 1 second to respect IndiaRestros' documented limit")
    try:
        scope = load_scope(args.areas)
        LOGGER.info("Fetching only the %d approved OSM boundary ways (no café tags)", len(scope["areas"]))
        polygons = fetch_approved_polygons(scope)
        records = []
        try:
            osm_document = json.loads(args.osm_input.read_text(encoding="utf-8"))
            records.extend(normalize_osm_records(osm_document))
            LOGGER.info("Using %d cafés from existing OSM collector output", len(records))
        except FileNotFoundError:
            LOGGER.warning("Existing OSM review JSON was not found; continuing with requested external sources")
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            raise ValueError(f"Could not read OSM candidate JSON: {type(exc).__name__}") from exc

        source_report = {}
        session = requests.Session()
        session.headers.update(COMMON_HEADERS)
        if not args.skip_indiarestros:
            try:
                ir_records, source_report["indiarestros"] = get_indiarestros(
                    session, polygons, args.delay)
                records.extend(ir_records)
            except (requests.RequestException, RuntimeError, ValueError) as exc:
                source_report["indiarestros"] = {"status": "failed", "error": str(exc)}
                LOGGER.error("IndiaRestros collection failed: %s", str(exc))
        if not args.skip_overture:
            try:
                overture_records, source_report["overture"] = get_overture_records(polygons, session)
                records.extend(overture_records)
            except Exception as exc:
                source_report["overture"] = {"status": "failed", "error": type(exc).__name__}
                LOGGER.error("Overture collection failed (%s); existing candidates are preserved", type(exc).__name__)

        merged, strong_duplicates, possible_duplicates = deduplicate_records(records)
        for record in merged:
            record["source_records"] = record.get("source_records") or []
            record["source_provider"] = ",".join(sorted({ref["provider"] for ref in record["source_records"]}))
            record["source_id"] = None
            record["approval_status"] = "pending"
            record["is_active"] = True
        report = {
            "records_before_deduplication": len(records),
            "unique_cafes_after_deduplication": len(merged),
            "strong_cross_source_duplicates_merged": strong_duplicates,
            "possible_duplicate_groups_for_review": len(possible_duplicates),
            "cafes_with_names": sum(bool(record.get("name")) for record in merged),
            "cafes_with_coordinates": sum(record.get("latitude") is not None and record.get("longitude") is not None for record in merged),
            "cafes_with_addresses": sum(bool(record.get("address")) for record in merged),
            "records_with_source_conflicts": sum(bool(record.get("source_conflicts")) for record in merged),
            "source_reports": source_report,
            "limitations": [
                "Coverage is exactly the twelve user-approved OSM polygons, not a municipal boundary.",
                "Overture's bounding box is only a coarse read prefilter; exact polygon containment determines inclusion.",
                "IndiaRestros has no exact polygon query; locality results outside the approved polygons are discarded.",
                "All collected café records remain pending until an administrator reviews and approves them.",
            ],
        }
        document = {
            "metadata": {
                "area": "User-approved Kota OSM polygon footprint",
                "coverage_scope": scope,
                "collected_at": datetime.now(timezone.utc).isoformat(),
                "sources": ["OpenStreetMap", "Overture Maps Foundation Places", "IndiaRestros API"],
                "attribution": "© OpenStreetMap contributors; Overture attribution is record-specific; see each IndiaRestros source page.",
                "osm_licence": "https://www.openstreetmap.org/copyright",
                "overture_licensing": "https://docs.overturemaps.org/attribution/",
                "indiarestros_terms": "https://indiarestros.com/terms",
            },
            "collection_report": report,
            "photo_discovery": {},
            "cafes": merged,
            "possible_duplicates": possible_duplicates,
        }
        output = args.output or (BASE_DIR / "instance" /
                                 f"kota_cafe_candidates_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json")
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        LOGGER.info("Review JSON saved to %s", output)
        LOGGER.info("Unique candidates: %d; strong source duplicates merged: %d; possible duplicate pairs: %d",
                    len(merged), strong_duplicates, len(possible_duplicates))
        return 0 if any(source_report.get(source, {}).get("unique_in_scope_records", 0)
                        for source in ("overture", "indiarestros")) or records else 1
    except (OSError, ValueError, RuntimeError) as exc:
        LOGGER.error("External collection stopped: %s", str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
