"""Non-Kota UCI prototype. Offline, standard library only. No Flask or database imports."""
import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import io
import json
import math
from pathlib import Path
import random
from statistics import mean

FILES = {
    "rating_final.csv": ("userID placeID rating food_rating service_rating", "utf-8-sig"),
    "chefmozcuisine.csv": ("placeID Rcuisine", "utf-8-sig"),
    "geoplaces2.csv": ("placeID latitude longitude the_geom_meter name address city state country "
                       "fax zip alcohol smoking_area dress_code accessibility price url Rambience "
                       "franchise area other_services", "latin-1"),
    "usercuisine.csv": ("userID Rcuisine", "utf-8-sig"),
}


def load(folder):
    """Check the complete input set before fitting. Cuisine rows are many-to-many."""
    paths = {name: folder / name for name in FILES}
    missing = [str(path) for path in paths.values() if not path.is_file()]
    if missing:
        raise ValueError("Missing input: " + ", ".join(missing))
    readers, manifest = {}, {}
    for name, path in paths.items():
        columns, encoding = FILES[name]
        raw = path.read_bytes()
        reader = csv.DictReader(io.StringIO(raw.decode(encoding), newline=""), strict=True)
        if sorted(reader.fieldnames or []) != sorted(columns.split()):
            raise ValueError(f"{name} requires columns {columns}")
        readers[name] = reader
        manifest[name] = dict(encoding=encoding, sha256=hashlib.sha256(raw).hexdigest())

    def rows(name):
        count = 0
        for count, row in enumerate(readers[name], 1):
            if None in row or None in row.values():
                raise ValueError(f"{name} malformed record {count}")
            for field in ("userID", "placeID", "Rcuisine"):
                if field in row and row[field].strip() in {"", "?"}:
                    raise ValueError(f"{name} missing {field} at record {count}")
            yield {key: value.strip() for key, value in row.items()}
        if not count:
            raise ValueError(f"{name} has no records")
        manifest[name]["rows"] = count

    places, ratings = {}, {}
    for row in rows("geoplaces2.csv"):
        p = row["placeID"]
        lat, lon = float(row["latitude"]), float(row["longitude"])
        if p in places or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError(f"Duplicate restaurant or invalid coordinates for {p}")
        places[p] = (math.radians(lat), math.radians(lon), row["price"].casefold())
    for row in rows("rating_final.csv"):
        key = (row["userID"], row["placeID"])
        if key in ratings or key[1] not in places or row["rating"] not in {"0", "1", "2"}:
            raise ValueError(f"Duplicate, unmatched or invalid rating at {key}")
        ratings[key] = int(row["rating"])
    cuisines, preferences = defaultdict(set), defaultdict(set)
    for row in rows("chefmozcuisine.csv"):
        if row["placeID"] in places:
            cuisines[row["placeID"]].add(row["Rcuisine"].casefold())
    for row in rows("usercuisine.csv"):
        preferences[row["userID"]].add(row["Rcuisine"].casefold())
    return ratings, places, dict(cuisines), dict(preferences), manifest


def split(ratings, seed):
    """Per-user holdout depends on identifiers and the seed only, never on the label."""
    by_user = defaultdict(list)
    for u, p in ratings:
        by_user[u].append(p)
    train, test = {}, {}
    for u in sorted(by_user):
        ids = sorted(by_user[u])
        random.Random(f"{seed}/{u}").shuffle(ids)
        n = min(len(ids)-1, max(1, round(len(ids)*0.20)))
        for i, p in enumerate(ids):
            (test if i < n else train)[u, p] = ratings[u, p]
    return train, test


def km(a, b):
    x = math.sin((a[0]-b[0])/2)**2 + math.cos(a[0])*math.cos(b[0])*math.sin((a[1]-b[1])/2)**2
    return 12742 * math.asin(math.sqrt(min(x, 1.0)))


def fit_rank(train, places, cuisines, preferences):
    """Learn item similarities and individual profiles using training pairs only."""
    visits, profile, counts = defaultdict(dict), defaultdict(dict), Counter()
    for (u, p), rating in sorted(train.items()):
        # Any observed visit is an exposure, with a larger weight for high ratings.
        visits[p][u] = profile[u][p] = 1 + rating
        counts[p] += 1
    norm = {p: math.sqrt(sum(v*v for v in visits[p].values())) for p in places}
    similarity = {}
    for p in places:
        for q in places:
            shared = sorted(visits[p].keys() & visits[q].keys())
            if shared:
                dot = sum(visits[p][v]*visits[q][v] for v in shared)
                similarity[p,q] = dot/(norm[p]*norm[q]) * len(shared)/(len(shared)+2)

    ranks = {"Popularity": {}, "Hybrid": {}}
    for u, weights in profile.items():
        unseen = sorted(places.keys() - weights.keys())
        total = sum(weights.values())

        def score(p):
            collaborative = proximity = price = 0.0
            for q, weight in weights.items():
                collaborative += weight * similarity.get((p,q), 0)
                proximity += weight / (1 + km(places[p], places[q])/2)
                if places[p][2] not in {"", "?"} and places[p][2] == places[q][2]:
                    price += weight
            labels = cuisines.get(p, set())
            likes = preferences.get(u, set())
            overlap = len(labels & likes)/math.sqrt(len(labels)*len(likes)) if labels and likes else 0.0
            # Fixed before evaluation. No validation or test-set parameter search.
            return ((collaborative + 0.20*proximity + 0.03*price)/total
                    + 0.03*overlap + 0.01*math.log1p(counts[p]))

        ranks["Popularity"][u] = sorted(unseen, key=lambda p: (-counts[p], p))
        ranks["Hybrid"][u] = sorted(unseen, key=lambda p: (-score(p), p))
    return ranks


def metrics(order, relevant, k):
    hits = [i for i, p in enumerate(order[:k], 1) if p in relevant]
    ideal = sum(1/math.log2(i+1) for i in range(1, min(k, len(relevant))+1))
    return dict(precision=len(hits)/k, recall=len(hits)/len(relevant), hit=float(bool(hits)),
                ndcg=sum(1/math.log2(i+1) for i in hits)/ideal)


def evaluate(train, test, places, ranks, seed):
    relevant, seen = defaultdict(set), defaultdict(set)
    for u, p in train:
        seen[u].add(p)
    for (u, p), value in test.items():
        if u not in seen or p not in places or p in seen[u]:
            raise ValueError("Holdout must be disjoint and retrievable for a known user")
        if value == 2:
            relevant[u].add(p)
    if not relevant:
        raise ValueError("No held-out top ratings to evaluate")
    for orders in ranks.values():
        if set(orders) != set(seen):
            raise ValueError("Unequal user sets")
        for u, order in orders.items():
            if len(order) != len(set(order)) or set(order) != places.keys()-seen[u]:
                raise ValueError("Candidate sets must contain every unseen item exactly once")
    result = dict(seed=seed, users=len(seen), places=len(places), train=len(train), test=len(test),
                  eligible_users=len(relevant), positives=sum(map(len, relevant.values())),
                  cold_items=len(places.keys()-{p for u,p in train}),
                  candidate_range=[len(places)-max(map(len,seen.values())),len(places)-min(map(len,seen.values()))],
                  scores={})
    for k in (5, 10):
        per_user = {}
        for method, orders in ranks.items():
            rows = [metrics(orders[u], relevant[u], k) for u in sorted(relevant)]
            per_user[method] = rows
            scores = {key:mean(row[key] for row in rows) for key in rows[0]}
            scores["distinct_items"] = len({p for order in orders.values() for p in order[:k]})
            scores["served_users"] = sum(len(order)>=k for order in orders.values())
            scores["users_with_hit"] = sum(int(r["hit"]) for r in rows)
            result["scores"].setdefault(method,{})[str(k)] = scores
        if k == 10:
            delta = [a["recall"]-b["recall"] for a,b in zip(per_user["Hybrid"],per_user["Popularity"])]
            rng = random.Random(seed)
            boot = sorted(sum(rng.choices(delta,k=len(delta)))/len(delta) for _ in range(5000))
            result["recall10_delta"] = dict(mean=mean(delta), lower=boot[124], upper=boot[4874],
                                             better=sum(d>0 for d in delta), worse=sum(d<0 for d in delta))
    return result


def report(r):
    lines = ["# UCI restaurant recommender · Non-Kota prototype", "",
             f"Seed {r['seed']} produced {r['train']} training ratings and {r['test']} held-out ratings. "
             f"{r['eligible_users']} of {r['users']} users had at least one held-out score of 2 "
             f"({r['positives']} positive pairs).", "",
             "| Method | K | Precision | Recall | Hit rate | NDCG | Users served | Restaurants exposed |",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for name, scores in r["scores"].items():
        for k, row in scores.items():
            lines.append(f"| {name} | {k} | {row['precision']:.4f} | {row['recall']:.4f} | "
                         f"{row['hit']:.4f} | {row['ndcg']:.4f} | {row['served_users']}/{r['users']} | "
                         f"{row['distinct_items']}/{r['places']} |")
    d = r["recall10_delta"]
    lines += ["", f"Hybrid minus popularity for recall@10 was {d['mean']:+.4f}. "
              f"The paired 95% user bootstrap interval was [{d['lower']:.4f}, {d['upper']:.4f}] "
              f"over 5,000 resamples of this split. {d['better']} users improved and {d['worse']} declined.",
              "", "## Protocol", "",
              "For each user, shuffle sorted place IDs using the seed and user ID. Hold out the nearest "
              "whole number to 20%, keeping at least one training example. The label never determines selection. "
              "Both methods rank all restaurants in geoplaces2 absent from that user's training data, "
              f"from {r['candidate_range'][0]} to {r['candidate_range'][1]} candidates per user. "
              "Ties use place ID. No sampled negatives, test tuning, food ratings or service ratings are used.",
              "", "Popularity ranks by training rating count. The hybrid fits item cosine similarity on training "
              "weights of 1 + rating, discounted by shared users / (shared users + 2). For each candidate, "
              "average similarity, proximity and same-price indicators over the user's training history weighted "
              "by 1 + rating. Proximity is 1 / (1 + distance in km / 2). Add these averages with weights "
              "1, 0.20 and 0.03, plus 0.03 times binary cuisine cosine and 0.01 times log(1 + training count).",
              "", "Quality measures are averaged equally over users with a held-out score of 2. Precision divides "
              "hits by K. Recall divides by held-out positives. Hit rate counts users with any hit. "
              "NDCG rewards earlier hits with a logarithmic discount. Coverage counts all users with K results "
              "and distinct restaurants appearing anywhere in their top K.",
              "", "## Limits", "",
              f"Only {r['places_with_cuisine']}/{r['places']} places had cuisine tags. All places remain eligible. "
              f"{r['users_with_cuisine']}/{r['users']} users had preferences. Missing matches contribute zero. "
              f"{r['cold_items']} restaurants had no training ratings. The profile and restaurant tables are "
              "assumed available at recommendation time. Their timing cannot be verified. A random split "
              "without timestamps cannot test future demand. Unrated items are unobserved. Geography can "
              "explain performance through local exposure. The bootstrap holds the fitted models and split fixed. "
              "This small sample does not establish results for new users or Kota.",
              "", "## Input audit", "", "| File | Rows | Encoding | SHA-256 |", "|---|---:|---|---|"]
    for name, info in r["inputs"].items():
        lines.append(f"| {name} | {info['rows']} | {info['encoding']} | {info['sha256']} |")
    return "\n".join(lines)+"\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--seed", type=int, default=2026)
    args = parser.parse_args()
    ratings, places, cuisine, prefs, manifest = load(args.data)
    train, test = split(ratings,args.seed)
    ranks = fit_rank(train,places,cuisine,prefs)
    results = evaluate(train,test,places,ranks,args.seed)
    results.update(inputs=manifest, places_with_cuisine=len(cuisine),
                   users_with_cuisine=len(prefs.keys() & ranks["Hybrid"].keys()))
    args.out.mkdir(parents=True,exist_ok=True)
    (args.out/"report.md").write_text(report(results),encoding="utf8")
    (args.out/"metrics.json").write_text(json.dumps(results,indent=2),encoding="utf8")
    with (args.out/"split.csv").open("w",newline="",encoding="utf8") as f:
        w = csv.writer(f)
        w.writerow(["userID","placeID","split"])
        for u,p in sorted(ratings):
            w.writerow([u,p,"train" if (u,p) in train else "test"])
    with (args.out/"top10.csv").open("w",newline="",encoding="utf8") as f:
        w = csv.writer(f)
        w.writerow(["method","userID","rank","placeID"])
        for method, orders in ranks.items():
            for u in sorted(orders):
                for i,p in enumerate(orders[u][:10],1):
                    w.writerow([method,u,i,p])
    print(report(results).split("## Protocol")[0])


if __name__ == "__main__":
    main()

