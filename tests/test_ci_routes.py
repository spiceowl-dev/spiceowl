import unittest

from scripts.route_ci import route, SHARDS
from scripts.suites import GROUPS, validate


class RoutingTests(unittest.TestCase):
    def test_all_modules_have_one_linux_owner(self):
        validate()
        self.assertCountEqual(" ".join(SHARDS).split(), GROUPS)

    def test_fallback_and_schedule(self):
        for paths in ([], ["unknown"], ["tests/test_deleted.py"]):
            self.assertTrue(route(paths)["run"])
            self.assertTrue(route(paths)["web"])
        self.assertEqual(len(route([], "schedule")["systems"]), 3)

    def test_paths(self):
        self.assertFalse(route(["docs/intro.md"])["run"])
        jobs = route(["skills/rnl-syntax/SKILL.md"])["matrix"]["include"]
        self.assertTrue(all(job["os"] == "ubuntu-latest" for job in jobs))
        self.assertEqual(len(jobs), 1)
        self.assertIn("guidance", jobs[0]["suite"])
        jobs = route(["tests/test_working_design.py"])["matrix"]["include"]
        self.assertTrue(any(job["os"] == "windows-latest" for job in jobs))
        with self.assertRaises(ValueError):
            route([], "workflow_dispatch", suites="bogus")
