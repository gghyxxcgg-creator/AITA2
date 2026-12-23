import unittest

from mini_ai import build_report, performance_score, score_format


class MiniAITests(unittest.TestCase):
    def test_missing_views_are_unknown(self):
        self.assertIsNone(performance_score({"likes": 100}))

    def test_follower_conversion_is_prioritized_when_available(self):
        follow_winner = {"views": 1000, "follows": 10, "likes": 20}
        like_winner = {"views": 1000, "follows": 0, "likes": 200}
        self.assertGreater(
            performance_score(follow_winner, True),
            performance_score(like_winner, True),
        )

    def test_format_score_learns_from_matching_posts(self):
        posts = {
            "1": {"hook_style": "dialogue_open", "structure": "delayed_reveal",
                  "metrics": {"views": 1000, "follows": 12, "shares": 20}},
            "2": {"hook_style": "dialogue_open", "structure": "delayed_reveal",
                  "metrics": {"views": 1000, "follows": 10, "shares": 18}},
            "3": {"hook_style": "direct_confession", "structure": "confrontation_build",
                  "metrics": {"views": 1000, "follows": 1, "shares": 2}},
        }
        winner = score_format("dialogue_open", "delayed_reveal", posts)
        weaker = score_format("direct_confession", "confrontation_build", posts)
        self.assertGreater(winner, weaker)

    def test_empty_data_produces_honest_report(self):
        report = build_report({"posts": {}}, generated_at="fixed")
        self.assertIn("no Groq or paid AI API", report)
        self.assertIn("Not enough post analytics", report)

    def test_report_does_not_claim_follower_data_when_missing(self):
        report = build_report({"posts": {
            "a": {"hook_style": "dialogue_open", "structure": "delayed_reveal",
                  "metrics": {"views": 500, "likes": 30, "shares": 4}}
        }}, generated_at="fixed")
        self.assertIn("follower data unavailable", report)


if __name__ == "__main__":
    unittest.main()
