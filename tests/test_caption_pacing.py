"""Splitting captions into one- or two-word captions with estimated word timing."""
import unittest
from unittest.mock import patch

from src.utils import subtitle_live as live
from src.utils.caption_pacing import pace_captions


def cap(text, start, end):
    return {"id": str(start), "text": text, "start": start, "end": end, "words": []}


class PaceCaptionsTest(unittest.TestCase):
    def test_one_word_per_caption_when_each_word_is_long_enough(self):
        plan = pace_captions([cap("Floripa 2027", 100, 140)], fps=30, max_words=2, min_seconds=0.17)
        self.assertEqual([c["text"] for c in plan["captions"]], ["Floripa", "2027"])
        self.assertEqual(plan["captions"][0]["start"], 100)
        self.assertEqual(plan["captions"][-1]["end"], 140)
        self.assertEqual(plan["captions"][0]["end"], plan["captions"][1]["start"])

    def test_word_time_follows_letter_count(self):
        plan = pace_captions([cap("ab abcdef", 0, 80)], fps=30, max_words=1, min_seconds=0)
        self.assertEqual([(c["start"], c["end"]) for c in plan["captions"]], [(0, 20), (20, 80)])

    def test_a_word_that_would_flash_joins_a_neighbour(self):
        # 32 frames at 59.94: "o" 3, "destino" 23, "do" 6. Alone, "o" and "do" are under 0.17 s.
        plan = pace_captions([cap("o destino do", 216268, 216300)], fps=59.94, max_words=2, min_seconds=0.17)
        self.assertEqual([c["text"] for c in plan["captions"]], ["o destino", "do"])
        self.assertEqual([len(c["words"]) for c in plan["captions"]], [2, 1])
        self.assertEqual(plan["short_captions"], [{"text": "do", "start": 216294, "frames": 6}])

    def test_words_tile_each_caption_and_never_exceed_max_words(self):
        plan = pace_captions([cap("vai ser o encontro nacional das Crews.", 0, 131)], fps=59.94, max_words=2)
        for c in plan["captions"]:
            self.assertLessEqual(len(c["words"]), 2)
            self.assertEqual(c["text"], " ".join(w["text"] for w in c["words"]))
            self.assertEqual(c["words"][0]["start"], c["start"])
            self.assertEqual(c["words"][-1]["end"], c["end"])
            for a, b in zip(c["words"], c["words"][1:]):
                self.assertEqual(a["end"], b["start"])
        self.assertEqual(" ".join(c["text"] for c in plan["captions"]), "vai ser o encontro nacional das Crews.")

    def test_text_fixes_apply_before_splitting(self):
        plan = pace_captions([cap("Uyuk Club.", 0, 60)], fps=30, fixes={"Uyuk": "Run"})
        self.assertEqual([c["text"] for c in plan["captions"]], ["Run", "Club."])

    def test_caption_shorter_than_its_word_count_is_kept_and_reported(self):
        plan = pace_captions([cap("a b c", 10, 12)], fps=30)
        self.assertEqual(plan["captions"], [])
        self.assertEqual(plan["skipped"], [{"id": "10", "reason": "fewer frames than words"}])

    def test_plan_lists_the_ids_it_replaces(self):
        plan = pace_captions([cap("um dois", 0, 40), cap("a b c", 50, 52)], fps=30)
        self.assertEqual(plan["delete"], ["0"])

    def test_rejects_bad_arguments(self):
        with self.assertRaises(ValueError):
            pace_captions([cap("um", 0, 10)], fps=30, max_words=0)
        with self.assertRaises(ValueError):
            pace_captions([cap("um", 0, 10)], fps=0)


class PaceCaptionsLiveTest(unittest.TestCase):
    READ = {"success": True, "timeline": "Reel", "track": 1, "fps": 30,
            "captions": [cap("Floripa 2027", 100, 140), cap("a b c", 150, 152)]}

    def run_live(self, params, read=None):
        with patch.object(live, "list_captions_live", return_value=read or self.READ) as listed, \
             patch.object(live, "write_captions_live", return_value={"success": True, "timeline": "Rev"}) as written:
            result = live.pace_captions_live("resolve", "project", "timeline", params, "safe_dir")
        return result, listed, written

    def test_writes_the_plan_as_one_delete_and_add_revision(self):
        result, _, written = self.run_live({"track": 1, "revision_name": "Rev", "dry_run": False})
        sent = written.call_args.args[3]
        self.assertEqual(sent["delete"], ["100"])
        self.assertEqual([c["text"] for c in sent["add"]], ["Floripa", "2027"])
        self.assertEqual((sent["track"], sent["revision_name"], sent["dry_run"]), (1, "Rev", False))
        self.assertEqual(result["pacing"], {"captions_before": 2, "captions_after": 3, "max_words": 2,
                                            "min_frames": 5, "short_captions": [],
                                            "skipped": [{"id": "150", "reason": "fewer frames than words"}]})
        self.assertTrue(result["success"])

    def test_read_failure_is_returned_and_nothing_is_written(self):
        failure = {"success": False, "error": "Native timeline export failed"}
        result, _, written = self.run_live({}, read=failure)
        self.assertEqual(result, failure)
        written.assert_not_called()

    def test_bad_argument_is_an_error_result_not_an_exception(self):
        result, _, written = self.run_live({"max_words": 0})
        self.assertEqual(result, {"success": False, "error": "max_words must be an integer of at least 1"})
        written.assert_not_called()

    def test_nothing_to_split_writes_nothing(self):
        read = {**self.READ, "captions": [cap("a b c", 150, 152)]}
        result, _, written = self.run_live({}, read=read)
        self.assertEqual((result["success"], result["changed"]), (True, False))
        written.assert_not_called()


if __name__ == "__main__":
    unittest.main()
