"""Read-only Kota Overture audit and an explicit, private MySQL five-row rehearsal."""
import argparse
from collections import Counter
import csv
from hashlib import sha256
import io
import json
import math
import os
from pathlib import Path
import re
from uuid import UUID

from scripts.collect_external_cafes import (BASE_DIR, DEFAULT_AREAS, area_ref, distance_metres,
        fetch_approved_polygons, load_scope, matching_areas, normalized)
from scripts.import_osm_cafes import AUTO_PUBLICATION_MIN_CONFIDENCE

COLUMNS = """name city state category latitude longitude overture_id source_url source_release
upstream_sources license overture_confidence source_operating_status verification_status
review_notes merged_source_ids""".split()
SEED_COLUMNS = """name address locality description contact opening_hours cuisine price_range avg_cost
maps_url website_url instagram_url rating rating_source info_source image_url image_source_url
menu menu_info verification_source_url verified_date""".split()
SEED = BASE_DIR / "static" / "kota_cafes_verified.csv"
LICENSE = "CDLA-Permissive-2.0"


def read_input(path, columns, count):
    raw = path.read_bytes()
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    if sorted(reader.fieldnames or []) != sorted(columns):
        raise ValueError(f"{path.name}: expected exactly {', '.join(columns)}")
    rows = list(reader)
    if len(rows) != count or any(None in r or None in r.values() for r in rows):
        raise ValueError(f"{path.name}: expected {count} complete CSV rows")
    return rows, sha256(raw).hexdigest()


def geometry(path, fetch=False):
    scope = load_scope(DEFAULT_AREAS)
    if fetch:
        polygons = fetch_approved_polygons(scope)
        with path.open("x", encoding="utf8") as f:
            json.dump(polygons, f)
    else:
        polygons = json.loads(path.read_text(encoding="utf8"))
    if [f["area"] for f in polygons] != scope["areas"]:
        raise ValueError("The geometry does not match the configured Kota ways")
    for f in polygons:
        ring = f["ring"]
        if (len(ring) < 4 or ring[0] != ring[-1] or
                any(not (-180 <= x <= 180 and -90 <= y <= 90) for x, y in ring) or
                not f["area"]["expected_tags"].items() <= f["tags"].items()):
            raise ValueError("Invalid Kota polygon or unexpected OSM tags")
    return polygons


def brand(name):
    # Strip branch suffixes and common descriptors only for review, never merge by name.
    root = normalized(re.split(r"\s+[-–—]\s+", name)[0])
    return " ".join(token for token in root.split() if token not in
                    {"the", "and", "cafe", "kota", "restaurant", "restro", "rooftop", "lounge"}) or root


def possible_match(a, b):
    x, y = brand(a["name"]), brand(b["name"])
    if x and y and (x == y or (min(len(x), len(y)) >= 5 and
            ((x+" ").startswith(y+" ") or (y+" ").startswith(x+" ")))):
        return "name or branch"
    distance = distance_metres(a, b)
    if distance is not None and (distance < 15 or (distance <= 50 and x and y and
            x.split()[0] == y.split()[0] and len(x.split()[0]) >= 4)):
        return f"nearby pin ({distance:.1f} m)"
    return None


def inspect_row(row, line, polygons):
    item = dict(line=line, name=row["name"].strip(), source=row, ids=[], areas=[],
                issues=[], exclusions=[], matches=[])
    try:
        if not item["name"] or len(item["name"]) > 140:
            raise ValueError("missing or invalid name")
        ids = [row["overture_id"]]
        merged = row["merged_source_ids"].strip()
        if merged:
            ids.extend(re.split(r"[,;|\s]+", merged))
        ids = [str(UUID(value)) for value in ids]
        if len(ids) != len(set(ids)):
            raise ValueError("repeated source ID")
        lat, lon = float(row["latitude"]), float(row["longitude"])
        confidence = float(row["overture_confidence"])
        if not (-90 <= lat <= 90 and -180 <= lon <= 180 and 0 <= confidence <= 1):
            raise ValueError("invalid coordinates or confidence")
        match = re.fullmatch(r"https://explore\.overturemaps\.org/#map=\d+/(-?[\d.]+)/(-?[\d.]+)",
                             row["source_url"])
        if not match or len(row["source_url"]) > 500 or any(
                not math.isclose(float(coord), value, abs_tol=1e-6)
                for coord, value in zip(match.groups(), (lat, lon))):
            raise ValueError("missing or mismatched Overture pin link")
        if (not re.fullmatch(r"\d{4}-\d\d-\d\d\.\d+", row["source_release"]) or
                not row["upstream_sources"].strip() or len(row["upstream_sources"]) > 350 or
                row["license"] != LICENSE):
            raise ValueError("missing or unexpected source metadata")
    except ValueError as exc:
        item["exclusions"].append(str(exc))
        return item
    item.update(ids=ids, latitude=lat, longitude=lon, confidence=confidence,
                areas=[area_ref(a) for a in matching_areas(lon, lat, polygons)])
    if (normalized(row["city"]) not in {"kota", "kota area"} or normalized(row["state"]) != "rajasthan"
            or not item["areas"]):
        item["exclusions"].append("outside configured Kota scope")
    name = normalized(item["name"])
    if (normalized(row["category"]) not in {"cafe", "coffee shop"} or
            re.search(r"\b(?:internet|cyber|gaming|computer) ?cafe\b", name)):
        item["exclusions"].append("non-café classification")
    elif not re.search(r"\b(?:cafe|coffee|espresso|chai|tea)\b", name):
        item["issues"].append("verify business type")
    if normalized(row["source_operating_status"]) not in {"", "open", "operating"}:
        item["exclusions"].append("check operating status")
    if row["verification_status"].strip().casefold() != "unverified":
        item["issues"].append("unexpected verification label")
    if row["review_notes"].strip():
        item["issues"].append("source review note")
    if confidence < AUTO_PUBLICATION_MIN_CONFIDENCE:
        item["issues"].append("confidence below 0.70")
    return item


def audit(csv_path, seed_path, geometry_path, fetch=False):
    rows, digest = read_input(csv_path, COLUMNS, 103)
    seed, seed_hash = read_input(seed_path, SEED_COLUMNS, 19)
    if seed_hash != read_input(SEED, SEED_COLUMNS, 19)[1]:
        raise ValueError("Attached verified seed differs from the checkout. Resolve before proceeding.")
    polygons = geometry(geometry_path, fetch)
    items = [inspect_row(r, idx, polygons) for idx, r in enumerate(rows, 2)]
    for idx, item in enumerate(items):
        for existing in seed:
            if reason := possible_match(item, existing):
                item["matches"].append(f"seed: {existing['name']} ({reason})")
        for other in items[:idx]:
            reason = ("shared source ID" if set(item["ids"]).intersection(other["ids"])
                      else possible_match(item, other))
            if reason:
                for left, right in ((item, other), (other, item)):
                    left["matches"].append(f"line {right['line']}: {right['name']} ({reason})")
    for item in items:
        item["decision"] = ("skipped" if item["exclusions"] else
                            "flagged" if item["matches"] or item["issues"] else "eligible")
    # Freeze selection before consulting DB state so replay cannot advance to the next five.
    eligible = sorted((i for i in items if i["decision"] == "eligible"),
                      key=lambda i: (-i["confidence"], i["line"]))
    return dict(csv_sha256=digest, seed_sha256=seed_hash,
                geometry_sha256=sha256(geometry_path.read_bytes()).hexdigest(),
                scope="Brewdar Kota search polygons, © OpenStreetMap contributors",
                counts=dict(Counter(i["decision"] for i in items)),
                selected=[i["line"] for i in eligible[:5]], records=items)


def stage_five(plan):
    """Insert only into disposable schemas. No update/publish path or substitute records."""
    from models import Cafe, CafeSource, db
    url = db.engine.url
    if not (url.get_backend_name() == "mysql" and url.host == "127.0.0.1" and url.port
            and url.port != 3306 and re.fullmatch(r"brew_test_auth_[a-f0-9]{16}", url.database or "")):
        raise RuntimeError("Stage only on a private disposable MySQL test schema")
    directory, port = db.session.execute(db.text("SELECT @@datadir, @@port")).one()
    if port != url.port or Path(directory).resolve() != Path(os.environ["BREWDAR_TEST_MYSQL_DIR"]).resolve():
        raise RuntimeError("Unexpected test instance")
    chosen = [r for r in plan["records"] if r["line"] in plan["selected"]]
    if len(chosen) != 5 or any(r["decision"] != "eligible" for r in chosen):
        raise ValueError("Need five eligible records from the dry run")
    inserted, skipped, flagged = [], [], []
    try:
        existing = [dict(name=c.name, latitude=c.latitude, longitude=c.longitude)
                    for c in Cafe.query.with_for_update().all()]
        seen = {s.source_id.casefold() for s in CafeSource.query.filter_by(provider="overture")
                .with_for_update().all()}
        for r in chosen:
            if seen.intersection(r["ids"]):
                skipped.append(r["line"])
                continue
            if any(possible_match(r, c) for c in existing):
                flagged.append(r["line"])
                continue
            raw = r["source"]
            cafe = Cafe(name=r["name"], latitude=r["latitude"], longitude=r["longitude"],
                        info_source="Overture Maps Foundation", approval_status="pending",
                        is_active=False, verification_status="unverified", claim_status="unclaimed")
            db.session.add(cafe)
            db.session.flush()
            for identity in r["ids"]:
                db.session.add(CafeSource(cafe_id=cafe.id, provider="overture", source_id=identity,
                    source_url=raw["source_url"], confidence=r["confidence"], licence_name=raw["license"],
                    licence_url="https://cdla.dev/permissive-2-0/",
                    attribution=f"Overture Maps Foundation · {raw['source_release']} · {raw['upstream_sources']}",
                    source_data={"csv_row": raw, "csv_sha256": plan["csv_sha256"], "line": r["line"],
                                 "review_only": True, "matched_search_areas": r["areas"],
                                 "scope_attribution": plan["scope"], "geometry_sha256": plan["geometry_sha256"]}))
            seen.update(r["ids"])
            inserted.append(r["line"])
            existing.append(r)
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return dict(imported=inserted, skipped=skipped, flagged=flagged)


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("csv", "seed", "geometry", "report"):
        parser.add_argument("--"+key, type=Path, required=True)
    return parser


if __name__ == "__main__":
    parser = arguments()
    parser.add_argument("--fetch-scope", action="store_true", help="Fetch only the configured OSM ways")
    args = parser.parse_args()
    result = audit(args.csv, args.seed, args.geometry, args.fetch_scope)
    with args.report.open("x", encoding="utf8") as output:
        json.dump(result, output, indent=2, ensure_ascii=False)
    print("Dry run, no database writes:", result["counts"], "Five-row plan:", result["selected"])

