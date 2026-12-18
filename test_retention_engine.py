import unittest

from retention_engine import extract_hook, hook_quality_score


class RetentionEngineTests(unittest.TestCase):
    def test_extracts_only_a_short_first_sentence(self):
        story = "My sister sold the one thing I asked her to protect. Then she blamed me."
        self.assertEqual(
            extract_hook(story, max_words=14),
            "My sister sold the one thing I asked her to protect."
        )

    def test_caps_long_hooks_without_leaking_the_second_sentence(self):
        story = "My boss secretly changed the schedule after I had already paid for childcare. I quit."
        hook = extract_hook(story, max_words=10)
        self.assertEqual(len(hook.rstrip("…").split()), 10)
        self.assertTrue(hook.endswith("…"))
        self.assertNotIn("I quit", hook)

    def test_specific_tension_hook_scores_above_generic_intro(self):
        strong = "My landlord changed the locks while my medication was still inside."
        generic = "Am I the jerk for being upset about what happened?"
        self.assertGreater(hook_quality_score(strong), hook_quality_score(generic))

    def test_empty_story_has_no_hook_or_score(self):
        self.assertEqual(extract_hook(""), "")
        self.assertEqual(hook_quality_score(""), 0)


if __name__ == "__main__":
    unittest.main()
