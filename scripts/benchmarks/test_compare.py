"""Synthetic CLI fixtures exercise ranking and input validation, not performance."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("compare.py")


def fixture(label, seed, duration):
    return {
        "label": label,
        "seed": str(seed),
        "num_prompts": 1000,
        "model_id": "fixture/model",
        "model_revision": "snapshot-v1",
        "gpu_shape": "fixture-x2",
        "gpu_count": "2",
        "workload_id": "fixture-a",
        "quality_suite": "checks-v2",
        "quality_score": "0.95",
        "bench_version": "0.22.1",
        "tokenizer_id": "fixture/tokenizer",
        "backend": "openai",
        "request_rate": "inf",
        "burstiness": 1.0,
        "max_concurrency": 32,
        "slo_ttft_ms": "400",
        "slo_e2el_ms": "4000",
        "completed": 995,
        "failed": 5,
        "duration": duration,
        "request_goodput": 990 / duration,
        "p99_ttft_ms": 360,
        "p99_e2el_ms": 3500,
    }


class CompareTest(unittest.TestCase):
    def setUp(self):
        self.runs = [
            fixture(label, seed, duration)
            for label, durations in [
                ("control", [12, 10, 11]),
                ("candidate", [15, 5, 16]),
            ]
            for seed, duration in enumerate(durations)
        ]

    def cli(self, status, *options):
        with tempfile.TemporaryDirectory() as folder:
            paths = []
            for index, row in enumerate(self.runs):
                path = Path(folder) / f"{index}.json"
                path.write_text(json.dumps(row), encoding="utf-8")
                paths.append(path)
            result = subprocess.run(
                [
                    sys.executable,
                    SCRIPT,
                    "--ttft-ms",
                    "400",
                    "--latency-ms",
                    "4000",
                    "--max-error-rate",
                    "0.005",
                    "--min-quality",
                    "0.95",
                    *options,
                    *paths,
                ],
                capture_output=True,
                text=True,
            )
        self.assertEqual(result.returncode, status, result.stderr or result.stdout)
        if status == 2:
            self.assertNotIn("Traceback", result.stderr)
            self.assertEqual(result.stdout, "")
            return result.stderr
        return json.loads(result.stdout)

    def test_median_better_than_one_fast_repeat(self):
        report = self.cli(0)
        self.assertEqual(report["winner"], "control")
        self.assertEqual(report["recipes"][0]["median_good_requests_s_gpu"], 45)
        self.assertEqual(report["recipes"][0]["runs"][0]["error_rate"], 0.005)

    def test_each_repeat_must_pass_all_gates(self):
        self.runs[0].update(
            p99_ttft_ms=401,
            p99_e2el_ms=4001,
            completed=994,
            failed=6,
            quality_score="0.94",
        )
        report = self.cli(0)
        self.assertEqual(report["winner"], "candidate")
        self.assertEqual(
            report["recipes"][1]["runs"][0]["failed_checks"],
            ["quality", "error rate", "p99 TTFT", "p99 latency"],
        )

    def test_tie_and_none_passing_are_distinct(self):
        self.runs = [
            fixture(label, seed, 10) for label in ("a", "b") for seed in range(3)
        ]
        report = self.cli(1)
        self.assertIsNone(report["winner"])
        self.assertEqual(report["outcome"], "tie")
        report = self.cli(1, "--max-error-rate", "0")
        self.assertIsNone(report["winner"])
        self.assertEqual(report["outcome"], "none passed")

    def test_missing_duplicate_or_unpaired_seeds(self):
        saved = list(self.runs)
        self.runs = saved[:3]
        self.assertIn("two distinct", self.cli(2))
        self.runs = saved[:2] + saved[3:5]
        self.assertIn("three distinct", self.cli(2))
        self.runs = saved + [saved[-1]]
        self.assertIn("duplicate seed", self.cli(2))
        self.runs = saved
        self.runs[-1]["seed"] = "42"
        self.assertIn("same set", self.cli(2))

    def test_reject_mixed_conditions(self):
        for key, value in {
            "gpu_count": "4",
            "gpu_shape": "different",
            "workload_id": "other mix",
            "model_revision": "snapshot-v2",
            "model_id": "other",
            "quality_suite": "other suite",
            "tokenizer_id": "other",
            "backend": "other",
            "bench_version": "other",
            "request_rate": 10,
            "burstiness": 2,
            "max_concurrency": 16,
            "slo_ttft_ms": "700",
            "slo_e2el_ms": "5000",
        }.items():
            with self.subTest(key=key):
                self.runs[-1] = {**fixture("candidate", 2, 16), key: value}
                self.assertIn(key, self.cli(2))

    def test_invalid_metrics_do_not_become_recommendations(self):
        for key, value in [
            ("request_goodput", None),
            ("request_goodput", 3000),
            ("request_goodput", 4.03),
            ("duration", 0),
            ("p99_ttft_ms", -1),
            ("p99_e2el_ms", float("nan")),
            ("quality_score", "inf"),
            ("quality_score", True),
            ("quality_score", 2),
            ("gpu_count", "0"),
            ("failed", 1),
            ("model_revision", "main"),
        ]:
            with self.subTest(key=key, value=value):
                self.runs[-1] = {**fixture("candidate", 2, 16), key: value}
                self.assertIn(key, self.cli(2))
        self.runs[-1] = fixture("candidate", 2, 16)
        del self.runs[-1]["quality_score"]
        self.assertIn("quality_score", self.cli(2))

    def test_all_requests_failed_is_a_failed_candidate(self):
        self.runs[1].update(
            completed=0, failed=1000, request_goodput=0, p99_ttft_ms=0, p99_e2el_ms=0
        )
        report = self.cli(0)
        self.assertEqual(report["winner"], "candidate")
        self.assertIn("zero goodput", report["recipes"][1]["runs"][1]["failed_checks"])

    def test_invalid_cli_limits(self):
        self.assertIn("--min-quality", self.cli(2, "--min-quality", "nan"))
        self.assertIn("--max-error-rate", self.cli(2, "--max-error-rate", "5"))


if __name__ == "__main__":
    unittest.main()
