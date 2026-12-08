"""Find Wikimedia Commons, Openverse, and existing OSM image candidates.

Search results are suggestions only. Nothing written by this tool is approved
for public display, downloaded, or imported into the Brewdar database.
"""
import argparse
from html.parser import HTMLParser
import json
import logging
from pathlib import Path
import time
from urllib.parse import unquote, urlparse

import requests


BASE_DIR = Path(__file__).resolve().parents[1]
DEFAULT_INPUT = BASE_DIR / "instance" / "osm_kota_cafes.json"
DEFAULT_OUTPUT = BASE_DIR / "instance" / "osm_kota_cafes_with_photos.json"
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
OPENVERSE_API = "https://api.openverse.org/v1/images/"
USER_AGENT = "BrewdarCollegeProject/1.0 (Kota café photo candidate review)"
ALLOWED_COMMONS_MIMES = {"image/jpeg", "image/png", "image/webp", "image/gif"}
LOGGER = logging.getLogger("brewdar.commons_collector")


class PhotoRateLimitError(RuntimeError):
    """A public source requested that this collector slow down."""


class PhotoSourceUnavailableError(RuntimeError):
    """A public image API is blocking or temporarily unavailable."""


class TextOnlyHTML(HTMLParser):
    """Turn Commons' HTML metadata into readable plain text."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def plain_text(value):
    if value is None:
        return None
    parser = TextOnlyHTML()
    parser.feed(str(value))
    result = " ".join("".join(parser.parts).split())
    return result or None


def metadata_value(metadata, key):
    item = metadata.get(key) or {}
    if not isinstance(item, dict):
        return plain_text(item)
    return plain_text(item.get("value"))


def safe_https_url(value, allowed_hosts=None):
    value = (value or "").strip()
    parsed = urlparse(value)
    if parsed.scheme != "https" or not parsed.hostname:
        return None
    if allowed_hosts and parsed.hostname.lower() not in allowed_hosts:
        return None
    return value


def commons_title_from_ref(value):
    """Recognize File: tags and Commons file-page URLs, but not arbitrary URLs."""
    value = (value or "").strip()
    parsed = urlparse(value)
    if parsed.hostname and parsed.hostname.lower() in {"commons.wikimedia.org", "www.commons.wikimedia.org"}:
        path = unquote(parsed.path)
        marker = "/wiki/"
        if path.startswith(marker):
            value = path[len(marker):].replace("_", " ")
    if value.casefold().startswith("file:"):
        return "File:" + value.split(":", 1)[1].strip()
    return None


class CommonsClient:
    def __init__(self, delay=1.0, session=None):
        self.delay = delay
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})
        self.last_request_at = 0.0

    def _get_pages(self, params):
        remaining = self.delay - (time.monotonic() - self.last_request_at)
        if remaining > 0:
            time.sleep(remaining)
        response = self.session.get(COMMONS_API, params=params, timeout=(10, 40))
        self.last_request_at = time.monotonic()
        if response.status_code == 429:
            retry_after = response.headers.get("Retry-After")
            raise PhotoRateLimitError("Wikimedia Commons returned HTTP 429; stop and retry later"
                                      + (f" (Retry-After: {retry_after}s)." if retry_after else "."))
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or payload.get("error"):
            detail = payload.get("error", {}).get("info", "invalid API response") if isinstance(payload, dict) else "invalid API response"
            raise ValueError(f"Wikimedia Commons API response error: {detail}")
        query = payload.get("query") or {}
        pages = query.get("pages") or []
        if isinstance(pages, dict):
            pages = list(pages.values())
        if not isinstance(pages, list):
            raise ValueError("Wikimedia Commons API returned an invalid pages list")
        return pages

    def search(self, search_text, limit):
        params = {
            "action": "query",
            "generator": "search",
            "gsrsearch": search_text,
            "gsrnamespace": 6,
            "gsrlimit": limit,
            "prop": "imageinfo",
            "iiprop": "url|mime|extmetadata",
            "iiextmetadatafilter": "ImageDescription|ObjectName|Artist|Credit|Attribution|LicenseShortName|LicenseUrl|UsageTerms",
            "format": "json",
            "formatversion": 2,
        }
        return self._get_pages(params)

    def lookup_file(self, title):
        params = {
            "action": "query",
            "titles": title,
            "prop": "imageinfo",
            "iiprop": "url|mime|extmetadata",
            "iiextmetadatafilter": "ImageDescription|ObjectName|Artist|Credit|Attribution|LicenseShortName|LicenseUrl|UsageTerms",
            "format": "json",
            "formatversion": 2,
        }
        return self._get_pages(params)


class OpenverseClient:
    """Use the public Openverse image API; results always remain unverified."""
    def __init__(self, delay=1.0, session=None):
        self.delay = delay
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})
        self.last_request_at = 0.0

    def search(self, search_text, limit):
        remaining = self.delay - (time.monotonic() - self.last_request_at)
        if remaining > 0:
            time.sleep(remaining)
        response = self.session.get(OPENVERSE_API, params={
            "q": search_text,
            "page_size": limit,
            "license": "cc0,by,by-sa",
            "mature": "false",
        }, timeout=(10, 40))
        self.last_request_at = time.monotonic()
        if response.status_code == 403:
            raise PhotoSourceUnavailableError("Openverse returned HTTP 403; it is unavailable from this network")
        if response.status_code == 429:
            retry_after = response.headers.get("Retry-After")
            raise PhotoRateLimitError(
                "Openverse rate limit reached (HTTP 429); stop and retry later"
                + (f"; wait {retry_after} seconds." if retry_after else ".")
            )
        response.raise_for_status()
        payload = response.json()
        results = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(results, list):
            raise ValueError("Openverse response did not contain a results list")
        return results


def candidate_from_openverse(result, query):
    """Keep only attributable, HTTPS raster candidates; do not approve a match."""
    if not isinstance(result, dict):
        return None
    image_url = safe_https_url(result.get("url"))
    source_url = safe_https_url(result.get("foreign_landing_url"))
    extension = (result.get("extension") or "").lower().lstrip(".")
    mime_type = {
        "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
        "webp": "image/webp", "gif": "image/gif",
    }.get(extension)
    if not image_url or not source_url or mime_type not in ALLOWED_COMMONS_MIMES:
        return None
    licence_code = plain_text(result.get("license"))
    licence_url = safe_https_url(result.get("license_url"))
    creator = plain_text(result.get("creator"))
    attribution = plain_text(result.get("attribution"))
    title = plain_text(result.get("title"))
    return {
        "source_kind": "openverse",
        "image_url": image_url,
        "source_url": source_url,
        "image_title": title,
        "description": plain_text(result.get("description")),
        "creator": creator,
        "licence_name": licence_code,
        "licence_url": licence_url,
        "attribution": attribution,
        "mime_type": mime_type,
        "licence_metadata_present": bool(licence_code and licence_url),
        "match_status": "unverified_candidate",
        "match_evidence": [
            "Returned by an Openverse text search; result text does not establish this is the café.",
            f"Search query: {query}",
            f"Openverse source: {plain_text(result.get('provider')) or 'not provided'}",
        ],
        "requires_human_review": True,
        "is_approved": False,
        "is_primary": False,
        "discovery_method": "openverse_name_location_search",
        "licence_review_note": (
            "Check the linked work page, creator, licence version, and café identity before approval."
            if licence_code and licence_url else
            "Licence metadata is incomplete; do not publish until verified on the source page."
        ),
    }

def candidate_from_commons(page, via, explicit_osm_ref=False):
    info_list = page.get("imageinfo") or []
    if not info_list:
        return None
    info = info_list[0]
    mime = (info.get("mime") or "").lower()
    image_url = safe_https_url(info.get("url"), {"upload.wikimedia.org"})
    source_url = safe_https_url(info.get("descriptionurl"), {"commons.wikimedia.org", "www.commons.wikimedia.org"})
    if not image_url or not source_url or mime not in ALLOWED_COMMONS_MIMES:
        return None
    metadata = info.get("extmetadata") or {}
    if not isinstance(metadata, dict):
        metadata = {}

    title = page.get("title")
    creator = metadata_value(metadata, "Artist") or metadata_value(metadata, "Credit")
    licence_name = metadata_value(metadata, "LicenseShortName") or metadata_value(metadata, "UsageTerms")
    licence_url = safe_https_url(metadata_value(metadata, "LicenseUrl"))
    attribution = metadata_value(metadata, "Attribution") or metadata_value(metadata, "Credit")
    if not attribution and creator:
        attribution = creator
    candidate = {
        "source_kind": "wikimedia_commons",
        "image_url": image_url,
        "source_url": source_url,
        "image_title": title,
        "description": metadata_value(metadata, "ImageDescription"),
        "creator": creator,
        "licence_name": licence_name,
        "licence_url": licence_url,
        "attribution": attribution,
        "mime_type": mime,
        "licence_metadata_present": bool(licence_name and licence_url),
        "match_status": "unverified_candidate",
        "match_evidence": [],
        "requires_human_review": True,
        "is_approved": False,
        "is_primary": False,
        "discovery_method": via,
    }
    if explicit_osm_ref:
        candidate["match_evidence"].append("OSM record contains this Wikimedia Commons file reference")
    else:
        candidate["match_evidence"].append("Returned by Commons search; search ranking does not verify the depicted café")
    if not candidate["licence_metadata_present"]:
        candidate["licence_review_note"] = "Licence name or licence URL is missing; do not publish until checked on the source page."
    else:
        candidate["licence_review_note"] = "Licence metadata was retrieved; administrator must confirm reuse terms and attribution before approval."
    return candidate


def existing_osm_candidate(reference):
    """Preserve OSM image URLs as unlicensed review candidates; do not fetch them."""
    if not isinstance(reference, dict) or reference.get("tag") != "image":
        return None
    image_url = safe_https_url(reference.get("value"))
    if not image_url:
        return None
    return {
        "source_kind": "osm_image_tag",
        "image_url": image_url,
        "source_url": None,
        "image_title": None,
        "description": None,
        "creator": None,
        "licence_name": None,
        "licence_url": None,
        "attribution": None,
        "mime_type": None,
        "licence_metadata_present": False,
        "match_status": "unverified_candidate",
        "match_evidence": ["OSM record contains an image URL; this alone does not establish café identity or reuse permission"],
        "requires_human_review": True,
        "is_approved": False,
        "is_primary": False,
        "discovery_method": "existing_osm_image_tag",
        "licence_review_note": "Source licence and photographer are unknown; do not display publicly until verified.",
    }


def deduplicate_candidates(candidates):
    unique = {}
    for candidate in candidates:
        if candidate:
            key = candidate.get("source_url") or candidate.get("image_url")
            unique.setdefault(key, candidate)
    return list(unique.values())


def search_text_for(cafe):
    name = " ".join((cafe.get("name") or "").split())
    area = " ".join((cafe.get("area") or "").split())
    parts = [f'"{name}"']
    if area:
        parts.append(area)
    parts.extend(["Kota", "Rajasthan"])
    return " ".join(parts)


def discover_for_cafe(cafe, commons_client, openverse_client, limit):
    candidates = []
    refs = cafe.get("existing_image_refs") or []

    # A Commons file explicitly referenced by OSM is a stronger lead, but it
    # still remains pending because the tag does not prove the image is suitable.
    for reference in refs:
        if not isinstance(reference, dict):
            continue
        if reference.get("tag") == "wikimedia_commons":
            title = commons_title_from_ref(reference.get("value"))
            if title:
                try:
                    pages = commons_client.lookup_file(title)
                    candidates.extend(
                        candidate_from_commons(page, "osm_wikimedia_commons_tag", explicit_osm_ref=True)
                        for page in pages
                    )
                except (PhotoRateLimitError, PhotoSourceUnavailableError):
                    raise
                except (requests.RequestException, ValueError) as exc:
                    LOGGER.warning("Could not inspect OSM Commons reference for %s: %s", cafe.get("osm_id"), exc)
        elif reference.get("tag") == "image":
            candidates.append(existing_osm_candidate(reference))

    name = (cafe.get("name") or "").strip()
    if name:
        try:
            pages = commons_client.search(search_text_for(cafe), limit)
            candidates.extend(candidate_from_commons(page, "commons_name_location_search") for page in pages)
        except (PhotoRateLimitError, PhotoSourceUnavailableError):
            raise
        except (requests.RequestException, ValueError) as exc:
            LOGGER.warning("Commons search failed for %s (%s): %s", name, cafe.get("osm_id"), exc)
            cafe["photo_search_error"] = str(exc)
            raise PhotoSourceUnavailableError("Wikimedia Commons request failed; stopping to avoid repeated requests") from exc
    else:
        cafe["photo_search_error"] = "No café name in OSM; Commons name search was skipped."

    query = search_text_for(cafe) if name else None
    if name and openverse_client:
        try:
            results = openverse_client.search(query, limit)
            candidates.extend(candidate_from_openverse(result, query) for result in results)
        except (PhotoRateLimitError, PhotoSourceUnavailableError):
            raise
        except (requests.RequestException, ValueError) as exc:
            LOGGER.warning("Openverse search failed for café source %s (%s)",
                           cafe.get("source_id") or cafe.get("osm_id"), type(exc).__name__)
            cafe["openverse_search_error"] = type(exc).__name__
            raise PhotoSourceUnavailableError("Openverse request failed; stopping to avoid repeated requests") from exc

    cafe["photo_search_query"] = query
    cafe["photo_candidates"] = deduplicate_candidates(candidates)
    cafe["photo_candidate_count"] = len(cafe["photo_candidates"])
    return cafe


def main():
    parser = argparse.ArgumentParser(description="Find photo candidates using Wikimedia Commons, Openverse, and OSM image references.")
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT, help="OSM collector JSON input")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="Enriched JSON output")
    parser.add_argument("--limit", type=int, default=5, help="Maximum Commons search results per named café (1–10; default 5)")
    parser.add_argument("--delay", type=float, default=1.0, help="Minimum seconds between Commons API requests (default 1)")
    parser.add_argument("--skip-openverse", action="store_true", help="Use Commons and OSM references only")
    parser.add_argument("--resume", action="store_true", help="Keep existing candidates and skip cafés with a completed photo search")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if not 1 <= args.limit <= 10:
        parser.error("--limit must be from 1 through 10")
    if args.delay < 0:
        parser.error("--delay cannot be negative")
    try:
        with args.input.open("r", encoding="utf-8") as source:
            document = json.load(source)
        cafes = document.get("cafes") if isinstance(document, dict) else None
        if not isinstance(cafes, list):
            raise ValueError("Input JSON must contain a cafes list")
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        LOGGER.error("Could not read OSM input: %s", exc)
        return 1

    commons_client = CommonsClient(delay=args.delay)
    openverse_client = None if args.skip_openverse else OpenverseClient(delay=args.delay)
    for index, cafe in enumerate(cafes, start=1):
        if not isinstance(cafe, dict):
            LOGGER.warning("Skipping malformed café item %d", index)
            continue
        if args.resume and "photo_candidate_count" in cafe:
            cafe.setdefault("photo_search_status", "completed")
            continue
        # A successful retry must clear stale "not searched" or transient
        # network errors left by an earlier partial run.
        cafe.pop("photo_search_error", None)
        cafe.pop("openverse_search_error", None)
        try:
            discover_for_cafe(cafe, commons_client, openverse_client, args.limit)
            cafe["photo_search_status"] = "failed" if cafe.get("photo_search_error") else "completed"
        except (PhotoRateLimitError, PhotoSourceUnavailableError) as exc:
            cafe["photo_search_status"] = "stopped_after_source_error"
            for unsearched in cafes[index:]:
                if isinstance(unsearched, dict):
                    unsearched["photo_search_error"] = "Not searched because the image source asked Brewdar to stop."
                    unsearched.setdefault("photo_search_status", "not_searched")
            document["photo_discovery"] = {
                "source": "Wikimedia Commons API and OSM image references",
                "collected_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "stopped_at_record": index,
                "error": str(exc),
                "stop_reason": "source_unavailable" if isinstance(exc, PhotoSourceUnavailableError) else "rate_limited",
                "blocked_source": "openverse" if isinstance(exc, PhotoSourceUnavailableError) else "wikimedia_commons",
                "notice": "Candidates remain unverified and unapproved.",
            }
            collection_report = document.setdefault("collection_report", {})
            candidates = [candidate for cafe in cafes if isinstance(cafe, dict)
                          for candidate in cafe.get("photo_candidates", []) if isinstance(candidate, dict)]
            collection_report.update({
                "photo_search_attempted": index,
                "photo_search_completed": sum("photo_candidate_count" in cafe for cafe in cafes if isinstance(cafe, dict)),
                "cafes_with_photo_candidates": sum(bool(cafe.get("photo_candidates")) for cafe in cafes if isinstance(cafe, dict)),
                "photograph_candidates": len(candidates),
                "verified_photographs": sum(candidate.get("match_status") == "verified" for candidate in candidates),
                "unverified_photographs": sum(candidate.get("match_status") != "verified" for candidate in candidates),
            })
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            LOGGER.error("Stopped photo discovery at item %d after a rate limit; partial review file saved", index)
            return 2
        LOGGER.info("%d/%d: %s — %d unapproved candidate(s)", index, len(cafes), cafe.get("name") or "unnamed OSM listing", cafe.get("photo_candidate_count", 0))
        if index % 5 == 0 or index == len(cafes):
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    document["photo_discovery"] = {
        "source": "Wikimedia Commons API, Openverse API, and image references already present in OpenStreetMap",
        "collected_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "api_url": COMMONS_API,
        "notice": "Candidates are unverified and unapproved. Search results alone do not establish that an image depicts a café or can be reused. Review the original source page, creator, licence, and attribution before approval. No source image is downloaded or hosted locally.",
    }
    collection_report = document.setdefault("collection_report", {})
    all_candidates = [
        candidate
        for cafe in cafes if isinstance(cafe, dict)
        for candidate in cafe.get("photo_candidates", [])
        if isinstance(candidate, dict)
    ]
    collection_report["photo_search_completed"] = sum(
        cafe.get("photo_search_status") == "completed" for cafe in cafes if isinstance(cafe, dict)
    )
    collection_report["cafes_with_photo_candidates"] = sum(
        bool(cafe.get("photo_candidates")) for cafe in cafes if isinstance(cafe, dict)
    )
    collection_report["photograph_candidates"] = len(all_candidates)
    collection_report["verified_photographs"] = sum(
        candidate.get("match_status") == "verified" for candidate in all_candidates
    )
    collection_report["unverified_photographs"] = sum(
        candidate.get("match_status") != "verified" for candidate in all_candidates
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    try:
        with args.output.open("w", encoding="utf-8", newline="\n") as destination:
            json.dump(document, destination, ensure_ascii=False, indent=2)
            destination.write("\n")
    except OSError as exc:
        LOGGER.error("Could not write photo candidate file: %s", exc)
        return 1
    LOGGER.info("Saved unapproved photo candidates to %s", args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
