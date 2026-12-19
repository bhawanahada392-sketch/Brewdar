"""Small offline checks with no app or database dependency."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.uci_recommender import FILES, evaluate, fit_rank, load, metrics, split


class PrototypeTests(unittest.TestCase):
    def test_missing_or_wrong_input(self):
        with TemporaryDirectory() as folder:
            directory = Path(folder)
            with self.assertRaisesRegex(ValueError,"Missing input"):
                load(directory)
            for name in FILES:
                (directory/name).write_text("wrong,input\n1,2\n",encoding="utf8")
            with self.assertRaisesRegex(ValueError,"requires columns"):
                load(directory)

    def test_split_and_predictions_are_independent_of_heldout_scores(self):
        ratings = {(u,str(i)):i%3 for u in ("u","v","w") for i in range(7)}
        train, test = split(ratings,2026)
        self.assertTrue(test and train)
        self.assertFalse(train.keys() & test.keys())
        self.assertEqual({**train,**test},ratings)
        changed = dict(reversed(list(ratings.items())))
        for key in test:
            changed[key] = (changed[key]+1)%3
        other, held = split(changed,2026)
        self.assertEqual(train,other)
        self.assertEqual(test.keys(),held.keys())
        places = {str(p):(0,0.01*p,"low") for p in range(22)}
        orders = fit_rank(train,places,{}, {})
        self.assertEqual(orders,fit_rank(other,places,{},{}))
        for method in orders.values():
            for u,order in method.items():
                self.assertEqual(set(order),{p for p in places if (u,p) not in train})
        with self.assertRaisesRegex(ValueError,"disjoint"):
            evaluate(train,train,places,orders,2026)

    def test_popularity_ties_and_unrated_items(self):
        places = {p:(0,0,"?") for p in "abcd"}
        train = {("u","a"):2, ("v","b"):0, ("w","b"):0, ("w","c"):2}
        rankings = fit_rank(train,places,{"d":{"coffee"}},{"u":{"coffee"}})
        self.assertEqual(rankings["Popularity"]["u"],["b","c","d"])
        self.assertIn("d",rankings["Hybrid"]["u"])

    def test_known_metric_values(self):
        m = metrics(["a","b","c"],{"b","d"},3)
        self.assertEqual((m["precision"],m["recall"],m["hit"]),(1/3,0.5,1))
        self.assertAlmostEqual(m["ndcg"],0.3868528072)

