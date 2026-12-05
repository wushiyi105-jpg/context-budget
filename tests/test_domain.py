import unittest
from app import domain


class ContextBudgetTest(unittest.TestCase):
    def test_budget_excludes_low_priority(self):
        result = domain.create({"query": "q", "budget_tokens": "40", "candidates": "a | high | 5 | 40\nb | low | 1 | 10"})
        self.assertEqual([x["id"] for x in result["selected"]], ["a"])
        self.assertEqual(len(result["excluded"]), 1)

    def test_repack_changes_budget(self):
        result = domain.create({"query": "q", "budget_tokens": "40", "candidates": "a | high | 5 | 40\nb | low | 1 | 10"})
        repacked = domain.act({"result": result}, "repack", {"note": "50"})
        self.assertEqual(repacked["budget"], 50)
        self.assertEqual(len(repacked["selected"]), 2)
