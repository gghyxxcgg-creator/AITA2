import unittest
from growth_report import build_report


class GrowthReportTests(unittest.TestCase):
    def test_empty_data_is_honest_about_missing_metrics(self):
        report = build_report({"posts": {}}, generated_at="fixed")
        self.assertIn("No usable post metrics", report)
        self.assertIn("not enough measured evidence", report)

    def test_reports_rates_and_never_invents_unavailable_watch_time(self):
        data = {"posts": {
            "p1": {"category": "family", "hook_style": "dialogue_open", "metrics": {"views": 1000, "likes": 50, "comments": 20, "shares": 10, "follows": 5}},
            "p2": {"category": "family", "hook_style": "dialogue_open", "metrics": {"views": 500, "likes": 20, "shares": 5}},
        }}
        report = build_report(data, generated_at="fixed")
        self.assertIn("Views: 1,500", report)
        self.assertIn("Follow conversion: 0.33%", report)
        self.assertIn("family: 2 post(s)", report)
        self.assertIn("Average watch time is not present", report)
        missing_follow_report = build_report({"posts": {"p": {"metrics": {"views": 10}}}}, generated_at="fixed")
        self.assertIn("Follower attribution", missing_follow_report)

    def test_supports_metrics_already_present_in_repository_records(self):
        data = {"posts": {"p1": {"category": "money", "metrics": {
            "views": 200, "reach": 180, "reactions": 12, "comments": 4,
            "shares": 3, "totalTimeWatched": 90, "averageTimeWatched": 12.5,
            "engagementRate": 0.095
        }}}}
        report = build_report(data, generated_at="fixed")
        self.assertIn("Reactions: 12", report)
        self.assertIn("Reaction rate: 6.00%", report)
        self.assertIn("View-weighted average watch time: 12.50 seconds", report)
        self.assertIn("follower attribution unavailable", report)

    def test_ignores_malformed_post_records(self):
        report = build_report({"posts": {"bad": None, "good": {"metrics": {"views": 10}}}}, generated_at="fixed")
        self.assertIn("Records with usable metrics: 1", report)


if __name__ == "__main__":
    unittest.main()
