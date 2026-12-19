"""Offline regression checks for the test runner itself."""
import json
import tempfile
import unittest
from pathlib import Path

import suite


class SuiteTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_threshold_and_ranking(self):
        search = suite.load()[1]
        rows = search["questions"]
        data = {q["id"]: q["expect"] if i < 24 else [] for i, q in enumerate(rows)}
        key = rows[0]["id"]
        data[key] = ["other"] * 4 + data[key]
        file = self.root / "results.json"
        file.write_text(json.dumps(data))
        self.assertEqual(0, suite.score(search, file))
        data[key].insert(0, "other")
        file.write_text(json.dumps(data))
        self.assertEqual(1, suite.score(search, file))
        del data[key]
        file.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            suite.score(search, file)

    def test_patch_paths_and_preconditions(self):
        root = self.root / "wiki"
        root.mkdir()
        (self.root / "outside.md").write_text("protected")
        with self.assertRaises(ValueError):
            suite.apply(root, [{"path": "../outside.md", "omit": True}])
        self.assertTrue((self.root / "outside.md").exists())
        (root / "knowledge").mkdir()
        page = "knowledge/a.md"
        (root / page).write_text("---\ntype: Page\n---\nx x")
        with self.assertRaises(ValueError):
            suite.apply(root, [{"path": page, "fields": {"type": "Test"}}])
        with self.assertRaises(ValueError):
            suite.apply(root, [{"path": page, "replace": {"before": "x", "after": "y"}}])


if __name__ == "__main__":
    unittest.main()
