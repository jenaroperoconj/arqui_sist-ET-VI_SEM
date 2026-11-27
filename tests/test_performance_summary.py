import unittest

from performance.local_benchmark import summarize


class PerformanceSummaryTests(unittest.TestCase):
    def test_nearest_rank_percentiles_and_error_rate(self):
        samples = [("home", "ok" if n < 100 else "http_503", float(n))
                   for n in range(100, 0, -1)]
        result = summarize(samples, seconds=5)
        self.assertEqual(result["latency_ms"], {"p50": 50.0, "p95": 95.0, "p99": 99.0})
        self.assertEqual(result["error_percent"], 1.0)
        self.assertEqual(result["throughput_rps"], 20.0)

    def test_single_sample_has_equal_percentiles(self):
        result = summarize([("product", "ok", 3.75)], seconds=1)
        self.assertEqual(result["latency_ms"], {"p50": 3.75, "p95": 3.75, "p99": 3.75})
        self.assertEqual(result["errors"], 0)


if __name__ == "__main__":
    unittest.main()
