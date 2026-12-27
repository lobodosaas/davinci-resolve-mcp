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


def spoken(text, start, end, starts):
    """A caption carrying Resolve's own word times; each word lasts until the next starts."""
    words = [{"text": w, "start": a, "end": b} for w, a, b in zip(text.split(), starts, [*starts[1:], end])]
    return {"id": str(start), "text": text, "start": start, "end": end, "words": words}


class SpokenWordTimesTest(unittest.TestCase):
    def test_captions_split_where_resolve_heard_the_next_word(self):
        plan = pace_captions([spoken("e... já!", 100, 170, [100, 158])], fps=59.94, max_words=1, min_seconds=0)
        self.assertEqual([(c["text"], c["start"], c["end"]) for c in plan["captions"]],
                         [("e...", 100, 158), ("já!", 158, 170)])

    def test_first_word_starts_with_the_caption_even_if_resolve_heard_it_earlier(self):
        plan = pace_captions([spoken("um dois", 100, 160, [99, 130])], fps=30, max_words=1, min_seconds=0)
        self.assertEqual([(c["start"], c["end"]) for c in plan["captions"]], [(100, 130), (130, 160)])

    def test_word_times_that_do_not_advance_fall_back_to_letter_count(self):
        # "a" and "gente" both heard at frame 100: no frame is left for "a".
        plan = pace_captions([spoken("ab abcdef", 0, 80, [0, 0])], fps=30, max_words=1, min_seconds=0)
        self.assertEqual([(c["start"], c["end"]) for c in plan["captions"]], [(0, 20), (20, 80)])

    def test_word_times_are_ignored_when_a_fix_changes_the_word_count(self):
        plan = pace_captions([spoken("JundRun Club", 0, 90, [0, 80])], fps=30, max_words=1, min_seconds=0,
                             fixes={"JundRun": "Jund Run"})
        self.assertEqual([c["text"] for c in plan["captions"]], ["Jund", "Run", "Club"])
        self.assertEqual(plan["captions"][0]["end"], 33)


class EmphasisTest(unittest.TestCase):
    """Chosen words in the highlight colour, the rest in the text colour.

    Measured on Word Highlight, Studio 21.1.1.10: a word that ended before the
    caption starts is never highlighted; one word covering the caption always is.
    """

    def words(self, plan):
        return [[(w["text"], w["start"], w["end"]) for w in c["words"]] for c in plan["captions"]]

    def test_emphasised_word_covers_its_caption_and_the_others_are_muted(self):
        plan = pace_captions([cap("Floripa 2027", 100, 140)], fps=30, max_words=1, min_seconds=0, emphasis=["2027"])
        self.assertEqual(self.words(plan), [[("Floripa", 99.5, 100)], [("2027", 125, 140)]])

    def test_plain_word_before_an_emphasised_one_shares_the_caption(self):
        # "do" alone would flash, so it joins "Brasil"; "do" is muted, "Brasil" covers the caption.
        plan = pace_captions([cap("do Brasil", 100, 128)], fps=59.94, emphasis=["brasil"])
        self.assertEqual([c["text"] for c in plan["captions"]], ["do Brasil"])
        self.assertEqual(self.words(plan), [[("do", 99.5, 100), ("Brasil", 100, 128)]])

    def test_plain_word_never_follows_an_emphasised_one_in_a_caption(self):
        # Resolve highlights the last listed word that started: a muted word after it blanks the highlight.
        plan = pace_captions([cap("Brasil do", 100, 128)], fps=59.94, emphasis=["Brasil"])
        self.assertEqual([c["text"] for c in plan["captions"]], ["Brasil", "do"])

    def test_neighbouring_emphasised_words_light_up_together_as_one_word(self):
        plan = pace_captions([cap("a year", 100, 112)], fps=59.94, emphasis=["a year"])
        self.assertEqual([c["text"] for c in plan["captions"]], ["a year"])
        self.assertEqual(self.words(plan), [[("a year", 100, 112)]])

    def test_a_phrase_matches_across_captions_ignoring_case_and_punctuation(self):
        plan = pace_captions([cap("destino do Jund", 0, 90), cap("Run Club.", 90, 150)], fps=30, max_words=1,
                             min_seconds=0, emphasis=["jund run club"])
        lit = [c["text"] for c in plan["captions"] if c["words"][-1]["end"] == c["end"]]
        self.assertEqual(lit, ["Jund", "Run", "Club."])
        self.assertEqual(plan["unmatched_emphasis"], [])

    def test_an_emphasis_entry_that_matches_nothing_is_reported(self):
        plan = pace_captions([cap("um dois", 0, 60)], fps=30, emphasis=["dois", "três"])
        self.assertEqual(plan["unmatched_emphasis"], ["três"])

    def test_empty_emphasis_mutes_every_word(self):
        plan = pace_captions([cap("um dois", 10, 70)], fps=30, max_words=1, min_seconds=0, emphasis=[])
        self.assertEqual(self.words(plan), [[("um", 9.5, 10)], [("dois", 29.5, 30)]])

    def test_a_caption_on_frame_zero_mutes_inside_its_first_half_frame(self):
        plan = pace_captions([cap("um", 0, 30)], fps=30, emphasis=[])
        self.assertEqual(self.words(plan), [[("um", 0, 0.5)]])

    def test_without_emphasis_words_keep_tiling_and_nothing_is_reported(self):
        plan = pace_captions([cap("um dois", 0, 60)], fps=30)
        self.assertNotIn("unmatched_emphasis", plan)

    def test_emphasis_must_be_a_list_of_text(self):
        with self.assertRaises(ValueError):
            pace_captions([cap("um", 0, 10)], fps=30, emphasis="um")


class WeakCaptionJoinsItsNeighbourTest(unittest.TestCase):
    """A caption too short to read, or a lone emphasised connective, joins the
    caption it touches: the one after it first, then the one before. max_words
    still holds, and so does the rule that no plain word follows an emphasised one.
    """

    def texts(self, plan):
        return [(c["text"], c["start"], c["end"]) for c in plan["captions"]]

    def test_a_caption_that_would_flash_joins_the_touching_caption_after_it(self):
        # "já" is 6 frames (0.1 s at 59.94). Its own caption has no room; the next one starts where it ends.
        plan = pace_captions([spoken("a gente já", 100, 122, [100, 104, 116]),
                              spoken("confirmou, dia", 122, 180, [122, 163])], fps=59.94)
        self.assertEqual(self.texts(plan), [("a gente", 100, 116), ("já confirmou,", 116, 163), ("dia", 163, 180)])
        self.assertEqual(plan["short_captions"], [])
        self.assertEqual([(w["text"], w["start"], w["end"]) for w in plan["captions"][1]["words"]],
                         [("já", 116, 122), ("confirmou,", 122, 163)])
        self.assertEqual(plan["delete"], ["100", "122"])

    def test_it_stays_alone_and_reported_when_the_next_caption_does_not_touch(self):
        plan = pace_captions([spoken("a gente já", 100, 122, [100, 104, 116]),
                              spoken("confirmou, dia", 130, 188, [130, 171])], fps=59.94)
        self.assertEqual(self.texts(plan)[:2], [("a gente", 100, 116), ("já", 116, 122)])
        self.assertEqual(plan["short_captions"], [{"text": "já", "start": 116, "frames": 6}])

    def test_it_stays_alone_when_both_neighbours_are_full(self):
        plan = pace_captions([spoken("a gente já", 100, 122, [100, 104, 116]),
                              spoken("o destino", 122, 150, [122, 125])], fps=59.94)
        self.assertEqual(self.texts(plan), [("a gente", 100, 116), ("já", 116, 122), ("o destino", 122, 150)])
        self.assertEqual(plan["short_captions"], [{"text": "já", "start": 116, "frames": 6}])

    def test_it_joins_the_caption_before_when_none_after_can_take_it(self):
        plan = pace_captions([cap("Salve", 100, 141), cap("e", 141, 146)], fps=59.94)
        self.assertEqual(self.texts(plan), [("Salve e", 100, 146)])
        self.assertEqual(plan["short_captions"], [])

    def test_a_join_never_puts_a_plain_word_after_an_emphasised_one(self):
        # "já" (emphasised, 6 frames) cannot take "vamos" after it, so it joins "muito" before it.
        plan = pace_captions([cap("muito", 100, 130), cap("já", 130, 136), cap("vamos", 136, 170)],
                             fps=59.94, emphasis=["já"])
        self.assertEqual(self.texts(plan), [("muito já", 100, 136), ("vamos", 136, 170)])
        self.assertEqual([(w["text"], w["start"], w["end"]) for w in plan["captions"][0]["words"]],
                         [("muito", 99.5, 100), ("já", 100, 136)])

    def test_an_emphasised_connective_never_stands_alone(self):
        # "de" lasts 13 frames, long enough to read, but a highlighted "de" on its own reads as a mistake.
        plan = pace_captions([spoken("dia 30", 284, 307, [284, 300]), spoken("de maio.", 307, 369, [307, 320])],
                             fps=59.94, emphasis=["30 de maio"])
        self.assertEqual(self.texts(plan), [("dia 30", 284, 307), ("de maio.", 307, 369)])
        self.assertEqual([(w["text"], w["start"], w["end"]) for w in plan["captions"][1]["words"]],
                         [("de maio.", 307, 369)])

    def test_a_plain_connective_and_an_emphasised_number_may_stand_alone(self):
        plan = pace_captions([spoken("e agora", 100, 160, [100, 130]), spoken("30 dias", 160, 220, [160, 190])],
                             fps=59.94, emphasis=["30"])
        self.assertEqual([c["text"] for c in plan["captions"]], ["e", "agora", "30", "dias"])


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

    def test_emphasis_reaches_the_plan_and_unmatched_entries_come_back(self):
        result, _, written = self.run_live({"max_words": 1, "min_seconds": 0, "emphasis": ["2027", "nada"]})
        sent = written.call_args.args[3]
        self.assertEqual([[w["text"] for w in c["words"] if w["end"] == c["end"]] for c in sent["add"]], [[], ["2027"]])
        self.assertEqual(result["pacing"]["unmatched_emphasis"], ["nada"])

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
