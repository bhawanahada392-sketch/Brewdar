"""Validate café provenance and automatically publish eligible listings.

Without --commit this script only writes a cleaned JSON report. With --commit,
well-supported, deduplicated listings are published automatically; uncertain
records stay withheld, and discovered photographs remain in admin review.
"""
import argparse
from functools import lru_cache
from datetime import datetime, timezone
from difflib import SequenceMatcher
import json
import logging
import math
from pathlib import Path
import re
import sys
import unicodedata
from urllib.parse import urlparse

from sqlalchemy.exc import SQLAlchemyError


BASE_DIR = Path(__file__).resolve().parents[1]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))
DEFAULT_INPUT = BASE_DIR / "instance" / "osm_kota_cafes_with_photos.json"
DEFAULT_OUTPUT = BASE_DIR / "instance" / "osm_kota_cafes_cleaned.json"
APPROVED_AREAS_PATH = BASE_DIR / "scripts" / "kota_search_areas.json"
APPROVED_GEOMETRY_PATH = BASE_DIR / "instance" / "kota_approved_search_areas_20261208.geojson"
AUTO_PUBLICATION_MIN_CONFIDENCE = 0.70
ALLOWED_IMAGE_MIMES = {"image/jpeg", "image/png", "image/webp", "image/gif"}
LOGGER = logging.getLogger("brewdar.osm_importer")


def text_value(value):
    if value is None:
        return None
    result = " ".join(str(value).split())
    return result or None


def identity_text(value):
    value = unicodedata.normalize("NFKD", text_value(value) or "")
    value = "".join(char for char in value if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", " ", value.casefold()).strip()


def safe_url(value, allowed_hosts=None):
    value = text_value(value)
    if not value:
        return None
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    if allowed_hosts and parsed.hostname.casefold() not in allowed_hosts:
        return None
    return value


def bounded_text(value, limit, field, issues, required=False):
    value = text_value(value)
    if not value:
        if required:
            issues.append(f"missing {field}")
        return None
    if len(value) > limit:
        issues.append(f"{field} exceeds {limit} characters")
        return None
    return value


def normalize_record(record, index):
    issues = []
    if not isinstance(record, dict):
        return None, [f"record {index} is not an object"]
    osm_type = record.get("osm_type")
    osm_id = text_value(record.get("osm_id"))
    if osm_type or osm_id:
        if osm_type not in {"node", "way", "relation"} or not osm_id or not osm_id.isdigit() or int(osm_id) < 1:
            issues.append("invalid OSM source identity")
    source_records = record.get("source_records") or []
    if not isinstance(source_records, list):
        issues.append("source_records must be a list")
        source_records = []
    valid_sources = []
    for source in source_records:
        if not isinstance(source, dict):
            issues.append("source record is not an object")
            continue
        provider = text_value(source.get("provider"))
        source_id = text_value(source.get("source_id"))
        if not provider or not re.fullmatch(r"[a-z0-9_-]{2,40}", provider.casefold()) or not source_id or len(source_id) > 180:
            issues.append("source provider or source ID is invalid")
            continue
        source_url = safe_url(source.get("source_url"))
        if source.get("source_url") and not source_url:
            issues.append("source URL is invalid")
            continue
        confidence = source.get("confidence")
        try:
            confidence = float(confidence) if confidence is not None else None
        except (TypeError, ValueError):
            issues.append("source confidence is not numeric")
            continue
        if confidence is not None and not 0 <= confidence <= 1:
            issues.append("source confidence must be between 0 and 1")
            continue
        valid_sources.append({**source, "provider": provider.casefold(), "source_id": source_id,
                              "source_url": source_url, "confidence": confidence})
    if osm_type in {"node", "way", "relation"} and osm_id and osm_id.isdigit() and int(osm_id) > 0:
        if not any(source.get("provider") == "osm" for source in valid_sources):
            valid_sources.append({"provider": "osm", "source_id": f"{osm_type}/{osm_id}",
                                  "source_url": safe_url(record.get("osm_url")), "confidence": None,
                                  "licence_name": "Open Database License (ODbL)",
                                  "licence_url": "https://opendatacommons.org/licenses/odbl/1-0/",
                                  "attribution": "© OpenStreetMap contributors",
                                  "source_data": {"osm_type": osm_type, "osm_id": osm_id,
                                                  "osm_tags": record.get("osm_tags"),
                                                  "search_areas": record.get("search_areas")}})
    if not valid_sources:
        issues.append("record has no valid OSM or external source identity")

    name = bounded_text(record.get("name"), 140, "name", issues, required=True)
    address = bounded_text(record.get("address"), 240, "address", issues)
    area = bounded_text(record.get("area"), 100, "area", issues)
    phone = bounded_text(record.get("phone"), 160, "phone", issues)
    email = bounded_text(record.get("email"), 160, "email", issues)
    if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        issues.append("email does not have a valid basic address format")
    hours = text_value(record.get("opening_hours"))
    website = record.get("website")
    if website:
        website = safe_url(website)
        if not website:
            issues.append("website is not a valid HTTP or HTTPS URL")
        elif len(website) > 500:
            issues.append("website exceeds 500 characters")
            website = None

    latitude = record.get("latitude")
    longitude = record.get("longitude")
    try:
        latitude = float(latitude) if latitude is not None else None
        longitude = float(longitude) if longitude is not None else None
    except (TypeError, ValueError):
        issues.append("coordinates are not numeric")
        latitude = longitude = None
    if latitude is not None and not -90 <= latitude <= 90:
        issues.append("latitude is outside -90 to 90")
        latitude = None
    if longitude is not None and not -180 <= longitude <= 180:
        issues.append("longitude is outside -180 to 180")
        longitude = None
    if (latitude is None) != (longitude is None):
        issues.append("incomplete coordinate pair")
        latitude = longitude = None

    if issues:
        return None, [f"record {index}: {issue}" for issue in issues]
    return {
        **record,
        "osm_type": osm_type,
        "osm_id": osm_id,
        "source_records": valid_sources,
        "name": name,
        "address": address,
        "area": area,
        "phone": phone,
        "email": email,
        "website": website,
        "opening_hours": hours,
        "latitude": latitude,
        "longitude": longitude,
    }, []


def point_in_ring(longitude, latitude, ring):
    inside = False
    previous = len(ring) - 1
    for index, (x1, y1) in enumerate(ring):
        x2, y2 = ring[previous]
        if ((y1 > latitude) != (y2 > latitude)) and longitude < (x2 - x1) * (latitude - y1) / (y2 - y1) + x1:
            inside = not inside
        previous = index
    return inside


@lru_cache(maxsize=1)
def approved_polygon_geometries():
    """Return only cached geometry for IDs in the user's approved scope file."""
    try:
        areas = json.loads(APPROVED_AREAS_PATH.read_text(encoding="utf-8"))["areas"]
        approved_ids = {str(area["osm_id"]) for area in areas if area.get("osm_type") == "way"}
        geojson = json.loads(APPROVED_GEOMETRY_PATH.read_text(encoding="utf-8"))
        features = [feature for feature in geojson.get("features", [])
                    if str((feature.get("properties") or {}).get("osm_id")) in approved_ids]
        if len(features) != len(approved_ids):
            return set(), []
        return approved_ids, features
    except (OSError, KeyError, TypeError, json.JSONDecodeError):
        return set(), []


def geometry_contains(longitude, latitude, features):
    for feature in features:
        geometry = feature.get("geometry") or {}
        coordinates = geometry.get("coordinates") or []
        polygons = [coordinates] if geometry.get("type") == "Polygon" else coordinates if geometry.get("type") == "MultiPolygon" else []
        for polygon in polygons:
            if polygon and point_in_ring(longitude, latitude, polygon[0]):
                return True
    return False


def publication_decision(record, approved_ids=None, geometry_features=None):
    """Return automatic-publication eligibility and specific withholding reasons."""
    reasons = []
    if approved_ids is None or geometry_features is None:
        approved_ids, geometry_features = approved_polygon_geometries()
    if not approved_ids or not geometry_features:
        reasons.append("approved area geometry is unavailable")
    area_refs = list(record.get("matched_search_areas") or [])
    if not area_refs:
        for source in record.get("source_records") or []:
            source_data = source.get("source_data") or {}
            area_refs.extend(source_data.get("matched_search_areas") or source_data.get("search_areas") or [])
    area_ids = {str(area.get("osm_id")) for area in area_refs if isinstance(area, dict) and area.get("osm_id")}
    if not area_ids or not area_ids.issubset(approved_ids):
        reasons.append("record has no valid approved-area provenance")
    latitude, longitude = record.get("latitude"), record.get("longitude")
    if latitude is None or longitude is None or not geometry_contains(longitude, latitude, geometry_features):
        reasons.append("coordinates are not inside an approved polygon")
    if not text_value(record.get("name")):
        reasons.append("café name is missing")
    if record.get("possible_duplicate_review"):
        reasons.append("record has a possible duplicate requiring resolution")
    if record.get("source_conflicts"):
        reasons.append("sources conflict on café details")

    supported_sources = []
    internet_cafe_classification = False
    for source in record.get("source_records") or []:
        if not isinstance(source, dict):
            continue
        provider = (source.get("provider") or "").casefold()
        data = source.get("source_data") or {}
        category = None
        confidence = source.get("confidence")
        if provider == "indiarestros":
            category = ((data.get("detail_record") or {}).get("kind") or "").casefold()
        elif provider == "overture":
            primary = (data.get("taxonomy_primary") or "").casefold()
            basic = (data.get("basic_category") or "").casefold()
            internet_cafe_classification |= primary == "internet_cafe"
            category = primary if primary in {"cafe", "coffee_shop"} else basic
        elif provider == "osm":
            tags = data.get("osm_tags") or {}
            category = "cafe" if tags.get("amenity") == "cafe" or tags.get("shop") == "coffee" else None
        if category not in {"cafe", "coffee_shop"}:
            continue
        if provider == "osm" or (isinstance(confidence, (int, float))
                                  and confidence >= AUTO_PUBLICATION_MIN_CONFIDENCE):
            supported_sources.append(source)
    if internet_cafe_classification and not any(source.get("provider") != "overture" for source in supported_sources):
        reasons.append("source classifies this place as an internet café")
    if not supported_sources:
        reasons.append("no café classification meets the source confidence threshold")
    if not record.get("source_records"):
        reasons.append("source identity is missing")
    return not reasons, reasons


def merge_exact_source_duplicates(records):
    """Combine repeated source identities without losing known fields."""
    by_key = {}
    duplicate_count = 0
    for record in records:
        primary = record["source_records"][0]
        key = (primary["provider"], primary["source_id"])
        if key not in by_key:
            by_key[key] = record
            continue
        duplicate_count += 1
        current = by_key[key]
        for field, value in record.items():
            if field == "photo_candidates":
                known = current.setdefault(field, [])
                known.extend(value or [])
            elif field == "source_records":
                known = {(item.get("provider"), item.get("source_id")) for item in current.get(field, [])}
                current.setdefault(field, []).extend(item for item in (value or [])
                                                     if (item.get("provider"), item.get("source_id")) not in known)
            elif not current.get(field) and value:
                current[field] = value
        LOGGER.info("Merged duplicate source identity %s/%s", *key)
    for record in by_key.values():
        if isinstance(record.get("photo_candidates"), list):
            unique = {}
            for candidate in record["photo_candidates"]:
                if isinstance(candidate, dict):
                    key = candidate.get("source_url") or candidate.get("image_url")
                    if key:
                        unique.setdefault(key, candidate)
            record["photo_candidates"] = list(unique.values())
    return list(by_key.values()), duplicate_count


def distance_metres(first, second):
    if None in (first.get("latitude"), first.get("longitude"), second.get("latitude"), second.get("longitude")):
        return None
    radius = 6371000
    lat1, lat2 = math.radians(first["latitude"]), math.radians(second["latitude"])
    dlat = lat2 - lat1
    dlon = math.radians(second["longitude"] - first["longitude"])
    haversine = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * radius * math.asin(min(1, math.sqrt(haversine)))


def possible_same_place(first, second):
    first_name, second_name = identity_text(first.get("name")), identity_text(second.get("name"))
    if not first_name or not second_name or SequenceMatcher(None, first_name, second_name).ratio() < 0.96:
        return False
    first_address = identity_text(first.get("address"))
    second_address = identity_text(second.get("address"))
    if first_address and second_address and first_address == second_address:
        return True
    distance = distance_metres(first, second)
    if distance is not None and distance <= 35:
        return True
    if distance is None and not first_address and not second_address:
        first_area, second_area = identity_text(first.get("area")), identity_text(second.get("area"))
        return bool(first_area and first_area == second_area)
    return False


def clean_document(document):
    if not isinstance(document, dict) or not isinstance(document.get("cafes"), list):
        raise ValueError("Input JSON must contain a cafes list")
    valid, invalid, identity_seen = [], [], set()
    for index, raw in enumerate(document["cafes"], start=1):
        record, issues = normalize_record(raw, index)
        if issues:
            invalid.extend({"record_index": index, "issue": issue, "record": raw} for issue in issues)
            continue
        source = record["source_records"][0]
        key = (source["provider"], source["source_id"])
        if key in identity_seen:
            # Keep the duplicate long enough for the merge step.
            valid.append(record)
            continue
        identity_seen.add(key)
        valid.append(record)

    valid, exact_duplicates_merged = merge_exact_source_duplicates(valid)
    possible_groups, flagged = [], set()
    for first_index, first in enumerate(valid):
        for second_index in range(first_index + 1, len(valid)):
            second = valid[second_index]
            if possible_same_place(first, second):
                flagged.update((first_index, second_index))
                possible_groups.append({
                    "reason": "Similar café name and matching address or nearby coordinates; human decision required.",
                    "identities": [{"sources": first["source_records"], "name": first["name"]},
                                   {"sources": second["source_records"], "name": second["name"]}],
                })
    for index, record in enumerate(valid):
        record["possible_duplicate_review"] = index in flagged
    eligible_count = 0
    reason_counts = {}
    for record in valid:
        eligible, reasons = publication_decision(record)
        record["automatic_publication_eligible"] = eligible
        record["publication_withholding_reasons"] = reasons
        eligible_count += int(eligible)
        for reason in reasons:
            reason_counts[reason] = reason_counts.get(reason, 0) + 1

    return {
        "metadata": document.get("metadata", {}),
        "collection_report": document.get("collection_report", {}),
        "photo_discovery": document.get("photo_discovery", {}),
        "cleaned_at": datetime.now(timezone.utc).isoformat(),
        "cleaning_summary": {
            "valid_unique_source_records": len(valid),
            "invalid_records": len(invalid),
            "exact_duplicate_source_records_merged": exact_duplicates_merged,
            "possible_duplicate_groups": len(possible_groups),
            "automatic_publication_eligible": eligible_count,
            "withheld_for_data_quality": len(valid) - eligible_count,
            "withholding_reasons": reason_counts,
        },
        "cafes": valid,
        "invalid_records": invalid,
        "possible_duplicates": possible_groups,
    }


def db_record_matches(first, second):
    return possible_same_place(first, second)


def candidate_to_model(candidate):
    if not isinstance(candidate, dict):
        return None, "candidate is not an object"
    source_kind = candidate.get("source_kind")
    image_url = safe_url(candidate.get("image_url"), {"upload.wikimedia.org"} if source_kind == "wikimedia_commons" else None)
    if not image_url or not image_url.startswith("https://") or len(image_url) > 500:
        return None, "candidate image URL must be valid HTTPS and no longer than 500 characters"
    source_url = safe_url(candidate.get("source_url"), {"commons.wikimedia.org", "www.commons.wikimedia.org"}
                          if source_kind == "wikimedia_commons" else None)
    if candidate.get("source_url") and (not source_url or not source_url.startswith("https://")):
        return None, "candidate source URL is invalid"
    if source_url and len(source_url) > 500:
        return None, "candidate source URL exceeds 500 characters"
    mime_type = text_value(candidate.get("mime_type"))
    if source_kind == "wikimedia_commons" and mime_type not in ALLOWED_IMAGE_MIMES:
        return None, "Commons candidate format is not an allowed raster image format"

    fields = {}
    for key, limit in (("image_title", 255), ("creator", 255), ("licence_name", 120), ("licence_url", 500), ("attribution", 500), ("discovery_method", 80)):
        value = text_value(candidate.get(key))
        if value and len(value) > limit:
            return None, f"candidate {key} exceeds {limit} characters"
        fields[key] = value
    if fields["licence_url"] and (not safe_url(fields["licence_url"]) or not fields["licence_url"].startswith("https://")):
        return None, "candidate licence URL must use HTTPS"
    evidence = candidate.get("match_evidence") or []
    if isinstance(evidence, list):
        fields["match_evidence"] = "\n".join(text_value(item) for item in evidence if text_value(item)) or None
    else:
        fields["match_evidence"] = text_value(evidence)
    fields.update({
        "image_url": image_url,
        "source_url": source_url,
        "description": text_value(candidate.get("description")),
        "mime_type": mime_type if mime_type and len(mime_type) <= 80 else None,
    })
    return fields, None


def stage_photo_candidates(cafe, record, db, candidate_model, report):
    """Add only new review leads; never modify an existing candidate."""
    for raw_candidate in record.get("photo_candidates", []):
        fields, issue = candidate_to_model(raw_candidate)
        if issue:
            report["skipped_photo_candidates"] += 1
            LOGGER.warning("Skipped photo candidate for %s: %s", cafe.name, issue)
            continue
        exists = candidate_model.query.filter_by(cafe_id=cafe.id, image_url=fields["image_url"]).first()
        if exists:
            continue
        db.session.add(candidate_model(cafe_id=cafe.id, **fields))
        report["staged_photo_candidates"] += 1


def write_json(path, document):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as output:
        json.dump(document, output, ensure_ascii=False, indent=2)
        output.write("\n")


def import_into_database(document):
    # Delayed imports let --dry-run clean data without connecting to MySQL.
    from app import app
    from models import Cafe, CafePhotoCandidate, CafeSource, db

    report = {"imported_cafes": 0, "automatically_published_cafes": 0,
              "withheld_for_data_quality": 0, "skipped_existing_source": 0,
              "skipped_possible_source_duplicate": 0,
              "skipped_possible_manual_duplicate": 0, "staged_source_records": 0,
              "staged_photo_candidates": 0, "skipped_photo_candidates": 0, "database_conflicts": []}
    with app.app_context():
        existing_cafes = Cafe.query.all()
        existing_by_osm = {(cafe.osm_type, cafe.osm_id): cafe for cafe in existing_cafes if cafe.osm_type and cafe.osm_id}
        source_to_cafe = {}
        conflicting_sources = set()
        for source_row in CafeSource.query.all():
            identity = (source_row.provider, source_row.source_id)
            previous = source_to_cafe.get(identity)
            if previous and previous.id != source_row.cafe_id:
                conflicting_sources.add(identity)
            else:
                source_to_cafe[identity] = db.session.get(Cafe, source_row.cafe_id)
        candidates_for_matching = [{
            "name": cafe.name, "address": cafe.address, "area": cafe.locality,
            "latitude": cafe.latitude, "longitude": cafe.longitude,
        } for cafe in existing_cafes]
        try:
            for record in document["cafes"]:
                osm_identity = (record.get("osm_type"), record.get("osm_id"))
                refs = record.get("source_records") or []
                eligible, reasons = publication_decision(record)
                record["automatic_publication_eligible"] = eligible
                record["publication_withholding_reasons"] = reasons
                if record.get("possible_duplicate_review"):
                    report["skipped_possible_source_duplicate"] += 1
                    LOGGER.warning("Withheld possible duplicate pending review: %s", record["name"])
                    continue
                if any((ref["provider"], ref["source_id"]) in conflicting_sources for ref in refs):
                    report["database_conflicts"].append({"name": record["name"], "reason": "A source identity is linked to multiple cafés; no changes were made."})
                    continue
                matches = {source_to_cafe[(ref["provider"], ref["source_id"])].id:
                           source_to_cafe[(ref["provider"], ref["source_id"])] for ref in refs
                           if (ref["provider"], ref["source_id"]) in source_to_cafe}
                if len(matches) > 1:
                    report["database_conflicts"].append({"name": record["name"], "reason": "Source identities point to different existing cafés; no merge was attempted."})
                    continue
                existing = next(iter(matches.values()), None)
                if existing is None and osm_identity[0] and osm_identity[1]:
                    existing = existing_by_osm.get(osm_identity)
                if existing is not None:
                    report["skipped_existing_source"] += 1
                    # A later JSON collection must not implicitly approve review-only CSV rows.
                    if any(isinstance(s.source_data, dict) and s.source_data.get("review_only")
                           for s in existing.sources):
                        continue
                    if eligible and existing.approval_status == "pending" and existing.info_source != "owner_submission":
                        existing.approval_status = "approved"
                        existing.is_active = True
                        report["automatically_published_cafes"] += 1
                    elif not eligible and existing.approval_status == "pending":
                        report["withheld_for_data_quality"] += 1
                    for ref in refs:
                        source_identity = (ref["provider"], ref["source_id"])
                        if source_identity in source_to_cafe:
                            continue
                        db.session.add(CafeSource(cafe_id=existing.id, provider=ref["provider"],
                            source_id=ref["source_id"], source_url=ref.get("source_url"),
                            confidence=ref.get("confidence"), licence_name=ref.get("licence_name"),
                            licence_url=ref.get("licence_url"), attribution=ref.get("attribution"),
                            source_data=ref.get("source_data")))
                        source_to_cafe[source_identity] = existing
                        report["staged_source_records"] += 1
                    stage_photo_candidates(existing, record, db, CafePhotoCandidate, report)
                    continue
                match = next((item for item in candidates_for_matching if db_record_matches(record, item)), None)
                if match:
                    matched_cafe = next((cafe for cafe in existing_cafes
                        if db_record_matches(record, {"name": cafe.name, "address": cafe.address,
                            "area": cafe.locality, "latitude": cafe.latitude, "longitude": cafe.longitude})), None)
                    if (matched_cafe is not None and matched_cafe.info_source == "owner_submission"
                            and matched_cafe.approval_status == "pending" and eligible):
                        matched_cafe.approval_status = "approved"
                        matched_cafe.is_active = True
                        matched_cafe.verification_source_url = next((ref.get("source_url") for ref in refs if ref.get("source_url")), None)
                        for ref in refs:
                            source_identity = (ref["provider"], ref["source_id"])
                            if source_identity in source_to_cafe:
                                continue
                            db.session.add(CafeSource(cafe_id=matched_cafe.id, provider=ref["provider"],
                                source_id=ref["source_id"], source_url=ref.get("source_url"),
                                confidence=ref.get("confidence"), licence_name=ref.get("licence_name"),
                                licence_url=ref.get("licence_url"), attribution=ref.get("attribution"),
                                source_data=ref.get("source_data")))
                            source_to_cafe[source_identity] = matched_cafe
                            report["staged_source_records"] += 1
                        report["automatically_published_cafes"] += 1
                        LOGGER.info("Published source-validated owner submission %s", matched_cafe.name)
                        continue
                    report["skipped_possible_manual_duplicate"] += 1
                    report["database_conflicts"].append({
                        "source_identities": [{"provider": ref["provider"], "source_id": ref["source_id"]} for ref in refs],
                        "collected_name": record["name"],
                        "possible_existing_name": match.get("name"),
                        "reason": "Name and address/location look similar; existing café was left unchanged.",
                    })
                    LOGGER.warning("Skipped possible existing café match: %s", record["name"])
                    continue

                cafe = Cafe(
                    name=record["name"],
                    address=record["address"],
                    locality=record["area"],
                    contact=record["phone"],
                    email=record["email"],
                    avg_cost=record.get("avg_cost"),
                    website_url=record["website"],
                    opening_hours=record["opening_hours"],
                    cuisine=record.get("cuisine"),
                    latitude=record["latitude"],
                    longitude=record["longitude"],
                    osm_type=record.get("osm_type"),
                    osm_id=record.get("osm_id"),
                    maps_url=next((ref.get("source_url") for ref in refs if ref.get("provider") == "osm"), None),
                    info_source=", ".join(sorted({ref["provider"] for ref in refs})),
                    verification_source_url=next((ref.get("source_url") for ref in refs if ref.get("source_url")), None),
                    approval_status="approved" if eligible else "pending",
                    is_active=True,
                    claim_status="unclaimed",
                    verification_status="unverified",
                )
                db.session.add(cafe)
                db.session.flush()
                report["imported_cafes"] += 1
                if eligible:
                    report["automatically_published_cafes"] += 1
                else:
                    report["withheld_for_data_quality"] += 1
                for ref in refs:
                    source_identity = (ref["provider"], ref["source_id"])
                    if source_identity in source_to_cafe:
                        continue
                    db.session.add(CafeSource(cafe_id=cafe.id, provider=ref["provider"],
                        source_id=ref["source_id"], source_url=ref.get("source_url"),
                        confidence=ref.get("confidence"), licence_name=ref.get("licence_name"),
                        licence_url=ref.get("licence_url"), attribution=ref.get("attribution"),
                        source_data=ref.get("source_data")))
                    source_to_cafe[source_identity] = cafe
                    report["staged_source_records"] += 1
                candidates_for_matching.append({
                    "name": cafe.name, "address": cafe.address, "area": cafe.locality,
                    "latitude": cafe.latitude, "longitude": cafe.longitude,
                })
                stage_photo_candidates(cafe, record, db, CafePhotoCandidate, report)
            db.session.commit()
        except Exception:
            db.session.rollback()
            raise
    return report


def main():
    parser = argparse.ArgumentParser(description="Validate, deduplicate, and automatically publish eligible Kota café records.")
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT, help="Photo-enriched OSM JSON input")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="Cleaned JSON report output")
    parser.add_argument("--commit", action="store_true", help="Write eligible cafés as public listings; keep ineligible cafés withheld and photos unapproved")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        with args.input.open("r", encoding="utf-8") as source:
            source_document = json.load(source)
        cleaned = clean_document(source_document)
        write_json(args.output, cleaned)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        LOGGER.error("Could not clean collected data: %s", exc)
        return 1

    summary = cleaned["cleaning_summary"]
    LOGGER.info("Cleaned records: %s valid, %s invalid, %s possible duplicate group(s); %s auto-publication eligible, %s withheld",
                summary["valid_unique_source_records"], summary["invalid_records"], summary["possible_duplicate_groups"],
                summary["automatic_publication_eligible"], summary["withheld_for_data_quality"])
    LOGGER.info("Saved cleaned review file to %s", args.output)
    if args.commit and not cleaned["cafes"]:
        LOGGER.error("No café records are available; database import was skipped. Re-run collection and photo discovery first.")
        return 1
    if not args.commit:
        LOGGER.info("Preview only; no database connection or write was attempted. Use --commit to publish eligible records automatically.")
        return 0
    try:
        report = import_into_database(cleaned)
    except SQLAlchemyError as exc:
        LOGGER.error("Database import failed and was rolled back: %s", str(exc).splitlines()[0])
        return 1
    except Exception as exc:
        LOGGER.error("Database import failed and was rolled back: %s", exc)
        return 1
    cleaned["database_import_summary"] = report
    try:
        write_json(args.output, cleaned)
    except OSError as exc:
        LOGGER.error("Database import finished, but its report could not be saved: %s", exc)
        return 1
    LOGGER.info("Added %s café record(s); automatically published %s and withheld %s; staged %s unapproved photo candidate(s).",
                report["imported_cafes"], report["automatically_published_cafes"],
                report["withheld_for_data_quality"], report["staged_photo_candidates"])
    LOGGER.info("Skipped %s existing source matches and %s possible existing-café duplicate(s).",
                report["skipped_existing_source"], report["skipped_possible_manual_duplicate"])
    LOGGER.info("Withheld %s possible source duplicate(s) for manual review.", report["skipped_possible_source_duplicate"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
