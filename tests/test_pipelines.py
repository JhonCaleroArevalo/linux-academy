import json
from pathlib import Path
import unittest

from academy.course import read_manifest
from academy.pipelines import SCENARIOS, run_scenario, stream


class GuidedPipelineTest(unittest.TestCase):
    def test_each_scenario_runs_with_real_streams(self):
        manifest = read_manifest(Path("course/v7/manifest.json"))
        exercise_keys = {exercise["id"] for unit in manifest["units"] for exercise in unit["exercises"]}
        self.assertLessEqual(SCENARIOS.keys(), exercise_keys)
        expected = {
            "stream-count": ((0, 1), "0\n", "2\n"),
            "grep-alternation": ((0, 2), "0\n", "2\n"),
            "field-inventory": ((0, 0), "      1 edge-a|west|ready\n      1 edge-b|east|hold\n      1 edge-c|east|ready\n",
                                "      2 east\n      1 west\n"),
            "field-line-endings": ((0, 1), "0\n", "1\n"),
            "count-services": ((0, 0), "      1 auth\n      1 auth\n      1 auth\n      1 cache\n      1 cache\n      1 worker\n",
                               "      3 auth\n      2 cache\n      1 worker\n"),
            "count-rank": ((0, 0), "9 edge\n", "120 auth\n"),
            "service-metrics-status-classes": ((0, 0), "3\n", "2\n"),
            "dns-private-negative": ((0, 0), "2\n", "1\n"),
            "batch-incident-ledger-inode-exhaustion": ((0, 0), "/mnt/cache\n", "/mnt/work\n"),
            "telemetry-correlation-oom": ((0, 0), "44\n52\n", "52\n"),
        }
        self.assertEqual(expected.keys(), SCENARIOS.keys())
        for key, (statuses, original, fixed) in expected.items():
            for version, stdout in (("observed", original), ("corrected", fixed)):
                with self.subTest(scenario=key, version=version):
                    result = run_scenario(key, version)
                    self.assertLess(len(json.dumps(result).encode()), 8192)
                    self.assertEqual((result["default_status"], result["pipefail_status"]),
                                     statuses if version == "observed" else (0, 0))
                    stages = result["stages"]
                    self.assertEqual(stages[-1]["stdout"]["sample"], stdout)
                    for prior, next_stage in zip(stages, stages[1:]):
                        self.assertEqual(prior["stdout"], next_stage["stdin"])

    def test_error_is_separate_from_a_no_match(self):
        error = run_scenario("grep-alternation", "observed")["stages"][0]
        missing = run_scenario("stream-count", "observed")["stages"][0]
        self.assertEqual(error["status"], 2)
        self.assertGreater(error["stderr"]["bytes"], 0)
        self.assertIsNone(error["discarded"])
        self.assertEqual(error["stdout"]["bytes"], 0)
        self.assertEqual(missing["status"], 1)
        self.assertEqual(missing["stderr"]["bytes"], 0)
        self.assertEqual(missing["discarded"], 4)
        self.assertEqual(run_scenario("count-services", "corrected")["stages"][-1]["discarded"], None)
        self.assertEqual(stream(b"ALPHA\nBETA")["lines"], 2)
        self.assertTrue(stream(b"x" * 350)["truncated"])
        with self.assertRaises(ValueError):
            run_scenario("stream-count", "/bin/bash")
