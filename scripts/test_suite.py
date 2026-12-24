"""Offline regression checks for the test runner itself."""
import io
import json
import os
import subprocess
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from pathlib import Path

import suite


class SuiteTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_search_conditions(self):
        queries = suite.unique(suite.load()[1]["questions"])
        compare = queries["q10"]["expect"]
        clips, video = compare["all_of"]
        self.assertFalse(suite.matches(compare, [clips, clips], 5))
        self.assertTrue(suite.matches(compare, [video, "a", "b", "c", clips], 5))
        self.assertFalse(suite.matches(compare, [video, "a", "b", "c", "d", clips], 5))
        term = queries["q29"]["expect"]
        for path in term["any_of"]:
            self.assertTrue(suite.matches(term, [path], 5))
        self.assertFalse(suite.matches(term, [], 5))

    def test_search_schema_requires_one_nonempty_condition(self):
        search = suite.load()[1]
        schema = suite.validator("search")
        paths = ["knowledge/a.md"]
        for invalid in ({}, paths, {"all_of": []}, {"any_of": []},
                        {"any_of": paths, "all_of": paths}, {"all_of": paths * 2}):
            with self.subTest(expect=invalid):
                search["questions"][0]["expect"] = invalid
                self.assertFalse(schema.is_valid(search))

    def test_threshold_and_ranking(self):
        search = suite.load()[1]
        rows = search["questions"]
        data = {q["id"]: next(iter(q["expect"].values())) if i < 48 else []
                for i, q in enumerate(rows)}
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

    def test_category_breakdown_only_total_controls_threshold(self):
        search = suite.load()[1]
        data = {q["id"]: next(iter(q["expect"].values())) for q in search["questions"]}
        synonyms = [q["id"] for q in search["questions"] if q["kind"] == "synonym"]
        for key in synonyms[3:]:
            data[key] = []
        results = self.root / "current.json"
        results.write_text(json.dumps(data))
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(0, suite.score(search, results))
        for row in ("direct: 15/15", "paraphrase: 15/15", "synonym: 3/15", "term: 15/15"):
            self.assertIn(row, output.getvalue())
        self.assertNotIn("Regressions", output.getvalue())

    def test_regression_visible_with_unchanged_total_and_category(self):
        search = suite.load()[1]
        data = {q["id"]: next(iter(q["expect"].values())) for q in search["questions"]}
        previous = self.root / "previous.json"
        results = self.root / "current.json"
        previous.write_text(json.dumps({**data, "q01": []}))
        results.write_text(json.dumps({**data, "q10": data["q10"][:1]}))
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(0, suite.score(search, results, previous))
        self.assertIn("Passed (top 5): 59/60", output.getvalue())
        self.assertIn("direct: 14/15 (93.3%)\n  Previous: 14/15. Regressions: q10. Improvements: q01",
                      output.getvalue())
        del data["q29"]
        previous.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "previous.json"):
            suite.score(search, results, previous)

    def test_custom_benchmark_uses_its_own_questions(self):
        search = suite.load()[1]
        search["wiki"]["repository"] = "https://gitlab.example.org/team/docs/wiki"
        search["questions"] = search["questions"][-1:]
        query = search["questions"][0]
        benchmark = self.root / "custom.yaml"
        benchmark.write_text(json.dumps(search))
        results = self.root / "results.json"
        results.write_text(json.dumps({query["id"]: query["expect"]["any_of"]}))
        args = Namespace(action="score", benchmark=benchmark, results=results, previous=None)
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(0, suite.run(args, self.root))
        self.assertIn("term: 1/1", output.getvalue())

    def test_comparison_rejects_old_30_question_run(self):
        search = suite.load()[1]
        current = self.root / "current.json"
        previous = self.root / "previous.json"
        current.write_text(json.dumps({q["id"]: [] for q in search["questions"]}))
        previous.write_text(json.dumps({f"q{n:02}": [] for n in range(1, 31)}))
        with self.assertRaisesRegex(ValueError, "previous.json"):
            suite.score(search, current, previous)

    def test_negative_passes_only_without_wiki_access(self):
        negative = suite.load()[5]
        ids = [q["id"] for q in negative["questions"]]
        data = {key: [] for key in ids}
        file = self.root / "negative.json"
        for key in ids[:3]:
            data[key] = ["knowledge/index.md"]
        file.write_text(json.dumps(data))
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(0, suite.quiet(negative, file))
        self.assertIn("Without wiki access: 12/15 (80.0%)", output.getvalue())
        self.assertIn("general: 2/5", output.getvalue())
        self.assertIn("Accessed: n01, n02, n03", output.getvalue())
        data[ids[3]] = ["knowledge/index.md"]
        file.write_text(json.dumps(data))
        with redirect_stdout(io.StringIO()):
            self.assertEqual(1, suite.quiet(negative, file))
        del data[ids[0]]
        file.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            suite.quiet(negative, file)

    def test_negative_flag_selects_the_set_and_rejects_previous(self):
        negative = suite.load()[5]
        file = self.root / "negative.json"
        file.write_text(json.dumps({q["id"]: [] for q in negative["questions"]}))
        args = Namespace(action="score", benchmark=None, results=file, previous=None, negative=True)
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(0, suite.run(args, self.root))
        self.assertIn("Without wiki access: 15/15", output.getvalue())
        args.previous = file
        with self.assertRaises(ValueError):
            suite.run(args, self.root)

    def test_install_lays_out_the_kit_and_commits_the_copy(self):
        def git(root, *command):
            return subprocess.check_output(
                ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@invalid",
                 "-c", "commit.gpgsign=false", *command], text=True)

        kit = self.root / "kit"
        (kit / "skills/wiki-query").mkdir(parents=True)
        (kit / "skills/wiki-query/SKILL.md").write_text("query")
        (kit / "bin/wiki").mkdir(parents=True)
        tool = kit / "bin/wiki/okf-scan"
        tool.write_text("#!/usr/bin/env python3\n")
        tool.chmod(0o755)
        (kit / "README.md").write_text("not part of an installed kit")
        git(kit, "init", "-q")
        git(kit, "add", "-A")
        git(kit, "commit", "-q", "-m", "kit")
        pin = git(kit, "rev-parse", "HEAD").strip()
        out = self.root / "wiki"
        (out / "knowledge").mkdir(parents=True)
        (out / "knowledge/a.md").write_text("page")
        self.assertEqual(pin, suite.install(kit, "HEAD", out))
        self.assertEqual("query", (out / ".agents/skills/wiki-query/SKILL.md").read_text())
        self.assertTrue(os.access(out / "bin/wiki/okf-scan", os.X_OK))
        self.assertFalse((out / "README.md").exists())
        self.assertEqual("", git(out, "status", "--porcelain"))
        self.assertIn("knowledge/a.md", git(out, "ls-files"))
        with self.assertRaises(subprocess.CalledProcessError):
            suite.install(kit, "no-such-ref", self.root / "other")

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
