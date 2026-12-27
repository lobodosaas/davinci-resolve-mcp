"""Tests for the Cut-IR Pass-1 mechanical detector and propose_cuts action."""
import unittest
from unittest import mock

import src.server as s
from src.utils import cut_ir


class FillerTest(unittest.TestCase):
    def test_filler_words(self):
        self.assertTrue(cut_ir._is_filler_only("um"))
        self.assertTrue(cut_ir._is_filler_only("Uh."))
        self.assertTrue(cut_ir._is_filler_only("um uh"))

    def test_filler_phrase(self):
        self.assertTrue(cut_ir._is_filler_only("you know"))

    def test_not_filler(self):
        self.assertFalse(cut_ir._is_filler_only("hello world"))
        self.assertFalse(cut_ir._is_filler_only(""))


class Pass1Test(unittest.TestCase):
    def test_detects_filler(self):
        cues = [{"text": "um", "start": 0, "end": 10},
                {"text": "the real point", "start": 12, "end": 60}]
        cuts = cut_ir.detect_cuts_pass1(cues)
        kinds = [c["kind"] for c in cuts]
        self.assertIn("filler", kinds)
        f = next(c for c in cuts if c["kind"] == "filler")
        self.assertEqual(f["span"], {"start": 0, "end": 10})
        self.assertEqual(f["action"], "lift")

    def test_detects_repeat(self):
        cues = [{"text": "let me start", "start": 0, "end": 20},
                {"text": "let me start", "start": 22, "end": 42}]
        kinds = [c["kind"] for c in cut_ir.detect_cuts_pass1(cues)]
        self.assertIn("stammer", kinds)

    def test_detects_long_pause(self):
        cues = [{"text": "first", "start": 0, "end": 20},
                {"text": "second", "start": 200, "end": 220}]
        cuts = cut_ir.detect_cuts_pass1(cues, long_pause_frames=48)
        pause = next(c for c in cuts if c["kind"] == "long_pause")
        self.assertEqual(pause["span"], {"start": 20, "end": 200})

    def test_no_false_positives(self):
        cues = [{"text": "a clean sentence", "start": 0, "end": 24},
                {"text": "another clean one", "start": 26, "end": 50}]
        self.assertEqual(cut_ir.detect_cuts_pass1(cues), [])

    def test_build_cut_list_shape(self):
        out = cut_ir.build_cut_list([{"text": "um", "start": 0, "end": 5}])
        self.assertEqual(out["cut_count"], 1)
        self.assertEqual(out["basis_cue_count"], 1)
        self.assertEqual(out["pass"], "mechanical")
        self.assertIn("Dry-run", out["note"])


class LanguageTest(unittest.TestCase):
    """English fillers are wrong for other languages: "um" is a Portuguese word."""

    def test_portuguese_keeps_um_and_cuts_its_own_hesitations(self):
        cues = [{"text": "um", "start": 0, "end": 10}, {"text": "Ahn...", "start": 10, "end": 20},
                {"text": "É.", "start": 20, "end": 30}, {"text": "hã, éé", "start": 30, "end": 40}]
        cuts = cut_ir.detect_cuts_pass1(cues, language="pt")
        self.assertEqual([(c["kind"], c["span"]["start"]) for c in cuts], [("filler", 10), ("filler", 30)])

    def test_english_stays_the_default(self):
        self.assertEqual(len(cut_ir.detect_cuts_pass1([{"text": "um", "start": 0, "end": 10}])), 1)

    def test_an_unknown_language_is_refused_with_the_known_ones(self):
        with self.assertRaisesRegex(ValueError, "en, pt"):
            cut_ir.detect_cuts_pass1([], language="xx")


class EndsTest(unittest.TestCase):
    """Silence before the first line and after the last one is a pause too."""
    CUES = [{"text": "first", "start": 1018, "end": 1100}, {"text": "second", "start": 1110, "end": 1500}]

    def test_head_and_tail_silence_are_proposed_when_the_timeline_span_is_known(self):
        cuts = cut_ir.detect_cuts_pass1(self.CUES, long_pause_frames=15, span=(1000, 1600))
        self.assertEqual([(c["kind"], c["span"]) for c in cuts],
                         [("long_pause", {"start": 1000, "end": 1018}), ("long_pause", {"start": 1500, "end": 1600})])
        self.assertIn("before the first line", cuts[0]["rationale"])
        self.assertIn("after the last line", cuts[1]["rationale"])

    def test_short_ends_and_an_unknown_span_propose_nothing(self):
        self.assertEqual(cut_ir.detect_cuts_pass1(self.CUES, long_pause_frames=100, span=(1000, 1600)), [])
        self.assertEqual(cut_ir.detect_cuts_pass1(self.CUES, long_pause_frames=15), [])

    def test_padding_keeps_a_margin_on_every_side_that_touches_speech(self):
        """A caption edge is where the transcriber heard the word, not where the sound starts."""
        cues = [{"text": "first", "start": 1018, "end": 1100}, {"text": "second", "start": 1130, "end": 1500}]
        cuts = cut_ir.detect_cuts_pass1(cues, long_pause_frames=15, span=(1000, 1600), pad_frames=6)
        self.assertEqual([c["span"] for c in cuts], [{"start": 1000, "end": 1012}, {"start": 1106, "end": 1124},
                                                     {"start": 1506, "end": 1600}])
        self.assertEqual(cuts[1]["evidence"], {"frames": 30, "kept_frames": 12})

    def test_a_pause_the_padding_uses_up_is_not_proposed(self):
        cues = [{"text": "first", "start": 1000, "end": 1100}, {"text": "second", "start": 1120, "end": 1600}]
        self.assertEqual(cut_ir.detect_cuts_pass1(cues, long_pause_frames=15, pad_frames=10), [])

    def test_ripple_marks_every_cut_to_close_its_gap(self):
        out = cut_ir.build_cut_list(self.CUES, long_pause_frames=15, span=(1000, 1600), ripple=True)
        self.assertEqual({c["action"] for c in out["cuts"]}, {"ripple_delete"})


class ProposeCutsFromTheTimelineTest(unittest.TestCase):
    def _call(self, params, fps="30"):
        tl = mock.Mock()
        tl.GetStartFrame.return_value, tl.GetEndFrame.return_value = 1000, 1600
        tl.GetSetting.side_effect = lambda key: fps if key == "timelineFrameRate" else None
        proj = mock.Mock()
        proj.GetCurrentTimeline.return_value = tl
        cues = {"cues": [{"text": "um", "start": 1018, "end": 1100}, {"text": "dois", "start": 1115, "end": 1500}]}
        with mock.patch.object(s, "_check", return_value=(None, proj, None)), \
             mock.patch.object(s, "_timeline_transcript", return_value=cues):
            return s.timeline("propose_cuts", params)

    def test_seconds_language_ripple_and_the_timeline_ends(self):
        out = self._call({"long_pause_seconds": 0.4, "language": "pt", "ripple": True, "pad_seconds": 0.1})
        self.assertEqual([(c["kind"], c["span"]["start"], c["span"]["end"], c["action"]) for c in out["cuts"]],
                         [("long_pause", 1000, 1015, "ripple_delete"), ("long_pause", 1103, 1112, "ripple_delete"),
                          ("long_pause", 1503, 1600, "ripple_delete")])
        self.assertEqual((out["long_pause_frames"], out["pad_frames"]), (12, 3))

    def test_frames_remain_the_default_unit(self):
        out = self._call({})
        self.assertEqual([(c["kind"], c["span"]["start"]) for c in out["cuts"]], [("filler", 1018), ("long_pause", 1500)])
        self.assertEqual(out["long_pause_frames"], 48)

    def test_an_unknown_language_is_an_error(self):
        self.assertIn("error", self._call({"language": "xx"}))


class ProposeCutsActionTest(unittest.TestCase):
    def _call(self, params):
        proj = mock.Mock()
        proj.GetCurrentTimeline.return_value = mock.Mock()
        with mock.patch.object(s, "_check", return_value=(None, proj, None)):
            return s.timeline("propose_cuts", params)

    def test_provided_cues(self):
        out = self._call({"cues": [
            {"text": "um", "start": 0, "end": 10},
            {"text": "the point", "start": 12, "end": 60},
        ]})
        self.assertGreaterEqual(out["cut_count"], 1)
        self.assertEqual(out["basis_cue_count"], 2)

    def test_dry_run_note(self):
        out = self._call({"cues": []})
        self.assertEqual(out["cut_count"], 0)
        self.assertIn("no edits", out["note"].lower())


if __name__ == "__main__":
    unittest.main()
