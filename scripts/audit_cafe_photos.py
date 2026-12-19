"""Read-only photo provenance audit. Pass --apply to unapprove unsafe shared images."""
import argparse
import sys
from collections import defaultdict
from urllib.request import Request, urlopen

sys.path.insert(0, __import__("os").path.dirname(__import__("os").path.dirname(__file__)))
from app import app, db
from models import CafePhoto

parser = argparse.ArgumentParser()
parser.add_argument("--apply", action="store_true")
args = parser.parse_args()

with app.app_context():
    photos = CafePhoto.query.order_by(CafePhoto.id).all()
    by_url = defaultdict(list)
    for photo in photos:
        by_url[photo.image_url].append(photo)
    changed = False
    for url, group in by_url.items():
        cafes = {p.cafe_id for p in group}
        if len(cafes) > 1:
            names = [p.cafe.name for p in group]
            branch = {name.split(" - ", 1)[0].strip().casefold() for name in names}
            logo = any(any(term in ((p.image_title or "") + " " + (p.image_url or "")).casefold() for term in ("logo", "hero")) for p in group)
            print(f"SHARED {url}: {', '.join(names)}")
            if args.apply:
                for photo in group:
                    photo.is_approved = False
                    changed = True
            if args.apply and len(branch) == 1 and logo:
                print(f"ADMIN REVIEW: shared brand logo/hero {url}")
    for photo in photos:
        if not photo.source_url or not photo.licence_name:
            print(f"MISSING PROVENANCE photo={photo.id} cafe={photo.cafe.name} source={bool(photo.source_url)} licence={bool(photo.licence_name)}")
        if (photo.image_url or "").startswith(("http://", "https://")):
            try:
                with urlopen(Request(photo.image_url, method="HEAD"), timeout=8) as response:
                    if response.status >= 400:
                        print(f"URL FAILED {response.status} photo={photo.id} {photo.image_url}")
            except Exception as exc:
                print(f"URL FAILED photo={photo.id} {photo.image_url}: {exc}")
    if changed:
        db.session.commit()
        print("Applied shared URL photo unapprovals.")
