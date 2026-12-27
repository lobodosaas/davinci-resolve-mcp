"""caption_live: transcribe when needed, then style and pace as ONE revision."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from src.utils import caption_styles
from src.utils import subtitle_live as live

ORIGINAL = [{"id": "100", "text": "Floripa 2027", "start": 100, "end": 140, "words": []}]


class CaptionLiveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="caption_live_"))
        self.timeline = Mock()
        self.timeline.GetTrackCount.return_value = 1
        self.requests = []
        self.transcribe = Mock(return_value={"success": True})
        self.slept = []
        self.written = ORIGINAL
        self.readback_captions = None    # None: Resolve kept what was written
        self.readback_inputs = None

    def codec(self, node, request, default_error=None):
        self.requests.append(request)
        operation = request.get("operation")
        if operation is None:            # the style edit
            self.styled = dict(request["inputs"])
            return {"templateId": request.get("preset", "Kept"), "after": self.styled, "output": request["output"]}
        if operation == "write_captions":
            self.written = request["add"]
            return {"captions": request["add"], "output": request["output"]}
        if operation == "inspect":
            return {"templateId": "Word Highlight", "inputs": self.readback_inputs or self.styled}
        if "readback" in request["source"]:
            return {"fps": 30, "captions": self.readback_captions or self.written}
        return {"fps": 30, "track": 1, "captions": ORIGINAL}

    def revise(self, resolve, project, timeline, params, safe_dir, *, dry_run, build, check, report, edited_track=None):
        self.revise_calls = getattr(self, "revise_calls", 0) + 1
        patch_ = build(self.tmp / "original.drt", self.tmp / "revision.drt", self.tmp)
        try:
            check(self.tmp / "readback.drt", patch_)
        except RuntimeError as exc:
            return {"success": False, "error": str(exc)}
        return {"success": True, "timeline": params.get("revision_name"), "patch": patch_, **report}

    def run_live(self, params):
        with patch.object(live, "_preflight", return_value=("node", bool(params.get("dry_run")), 1)), \
             patch.object(live, "_codec", side_effect=self.codec), \
             patch.object(live, "_revise", side_effect=self.revise), \
             patch.object(live.shutil, "copyfile") as self.copied, \
             patch.object(caption_styles, "USER_STYLES", self.tmp / "none.json"):
            result = live.caption_live("resolve", "project", self.timeline, params, "safe_dir",
                                       transcribe=self.transcribe, sleep=self.slept.append)
            self.kept = caption_styles.load().get("meu")
            return result

    def test_styles_and_paces_an_existing_track_as_one_revision(self):
        result = self.run_live({"style": "bold-yellow", "emphasis": ["2027"], "max_words": 1, "min_seconds": 0,
                                "revision_name": "Rev"})
        self.assertTrue(result["success"], result)
        self.transcribe.assert_not_called()
        self.assertEqual(self.revise_calls, 1)
        style, read, write = self.requests[:3]
        self.assertEqual((style["source"], style["preset"]), (str(self.tmp / "original.drt"), "Word Highlight"))
        self.assertEqual(style["inputs"], caption_styles.BUILT_IN["bold-yellow"]["inputs"])
        self.assertEqual((read["operation"], read["source"]), ("inspect_captions", style["output"]))
        self.assertEqual((write["operation"], write["source"], write["output"]),
                         ("write_captions", style["output"], str(self.tmp / "revision.drt")))
        self.assertEqual((write["delete"], [c["text"] for c in write["add"]]), (["100"], ["Floripa", "2027"]))
        self.assertEqual(result["pacing"]["captions_after"], 2)
        self.assertEqual((result["transcribed"], result["style"]), (False, "bold-yellow"))
        self.assertIn("subtitle_preset_controls", result["verified_components"])
        self.assertIn("word_timing", result["verified_components"])

    def test_transcribes_first_when_the_timeline_has_no_subtitle_track(self):
        self.timeline.GetTrackCount.side_effect = [0, 0, 1, 1, 1]
        self.timeline.GetItemListInTrack.side_effect = [["a"], ["a", "b"], ["a", "b"]]
        result = self.run_live({"revision_name": "Rev", "settings": {"language": "portuguese"}})
        self.assertTrue(result["success"], result)
        self.transcribe.assert_called_once_with()
        self.assertTrue(result["transcribed"])
        self.assertEqual(len(self.slept), 4, "no track, then 1 caption, then 2, then 2 again: stable")

    def test_gives_up_when_no_captions_appear_in_time(self):
        self.timeline.GetTrackCount.return_value = 0
        result = self.run_live({"wait_seconds": 6})
        self.assertFalse(result["success"])
        self.assertIn("No captions appeared within 6 s", result["error"])
        self.assertEqual(self.slept, [2, 2, 2])
        self.assertFalse(hasattr(self, "revise_calls"))

    def test_a_preview_never_starts_a_transcription(self):
        self.timeline.GetTrackCount.return_value = 0
        result = self.run_live({"dry_run": True})
        self.assertFalse(result["success"])
        self.assertIn("dry_run", result["error"])
        self.transcribe.assert_not_called()

    def test_an_unknown_style_is_refused_before_anything_runs(self):
        result = self.run_live({"style": "nao-existe"})
        self.assertFalse(result["success"])
        self.assertIn("Unknown caption style", result["error"])
        self.assertEqual(self.requests, [])

    def test_explicit_inputs_and_position_win_over_the_style(self):
        self.run_live({"style": "bold-yellow", "inputs": {"size": 0.2}, "position": [0.5, 0.37]})
        sent = self.requests[0]["inputs"]
        self.assertEqual((sent["size"], sent["position"], sent["font"]), (0.2, [0.5, 0.37], "Open Sans"))
        self.assertEqual(caption_styles.BUILT_IN["bold-yellow"]["inputs"]["size"], 0.13)

    def test_without_a_style_only_the_pacing_runs(self):
        result = self.run_live({"max_words": 1, "min_seconds": 0})
        self.assertTrue(result["success"], result)
        self.assertEqual([r.get("operation") for r in self.requests[:2]], ["inspect_captions", "write_captions"])
        self.assertEqual(self.requests[1]["source"], str(self.tmp / "original.drt"))
        self.assertNotIn("subtitle_preset_controls", result["verified_components"])

    def test_a_track_with_nothing_to_split_still_gets_its_style(self):
        with patch.object(live, "pace_captions", return_value={
                "captions": [], "delete": [], "skipped": [], "short_captions": [], "max_words": 2, "min_frames": 5}):
            result = self.run_live({"style": "bold-yellow"})
        self.assertTrue(result["success"], result)
        self.copied.assert_called_once_with(self.requests[0]["output"], self.tmp / "revision.drt")
        self.assertNotIn("write_captions", [r.get("operation") for r in self.requests])

    def test_fails_when_resolve_did_not_keep_the_captions_or_the_style(self):
        self.readback_captions = ORIGINAL
        self.assertIn("caption text or word timing", self.run_live({"style": "bold-yellow"})["error"])
        self.readback_captions, self.readback_inputs = None, {"size": 1}
        self.assertIn("subtitle controls", self.run_live({"style": "bold-yellow"})["error"])

    def test_save_style_keeps_the_look_once_resolve_retained_it(self):
        result = self.run_live({"style": "bold-yellow", "inputs": {"size": 0.2}, "save_style": "meu"})
        self.assertEqual(result["saved_style"], "meu")
        kept = self.kept
        self.assertEqual((kept["preset"], kept["inputs"]["size"], kept["inputs"]["font"]),
                         ("Word Highlight", 0.2, "Open Sans"))

    def test_save_style_keeps_nothing_when_the_revision_failed(self):
        self.readback_inputs = {"size": 1}
        result = self.run_live({"style": "bold-yellow", "save_style": "meu"})
        self.assertFalse(result["success"])
        self.assertFalse((self.tmp / "none.json").exists())

    def test_a_bad_save_style_name_is_refused_before_anything_runs(self):
        for name in ("bold-yellow", "Tem Espaço"):
            with self.subTest(name=name):
                result = self.run_live({"style": "bold-yellow", "save_style": name})
                self.assertFalse(result["success"])
        self.assertEqual(self.requests, [])

    def test_only_bundled_presets_run_in_one_revision(self):
        result = self.run_live({"preset": "Some Installed Title", "inputs": {"size": 0.1}})
        self.assertFalse(result["success"])
        self.assertIn("set_subtitle_preset", result["error"])


class SetSubtitlePresetStyleTest(unittest.TestCase):
    def test_a_style_name_fills_in_the_preset_and_inputs(self):
        with patch.object(caption_styles, "USER_STYLES", Path(tempfile.mkdtemp()) / "none.json"):
            params = live.with_style({"style": "bold-yellow", "inputs": {"size": 0.2}, "track": 1})
        self.assertEqual(params["preset"], "Word Highlight")
        self.assertEqual((params["inputs"]["size"], params["inputs"]["wordsPerLine"], params["track"]), (0.2, 3, 1))

    def test_no_style_leaves_the_call_as_it_was(self):
        self.assertEqual(live.with_style({"inputs": {"size": 0.2}}), {"inputs": {"size": 0.2}})

    def test_set_subtitle_preset_reports_an_unknown_style(self):
        timeline = Mock()
        timeline.GetTrackCount.return_value = 1
        with patch.object(live, "_preflight", return_value=("node", False, 1)), \
             patch.object(caption_styles, "USER_STYLES", Path(tempfile.mkdtemp()) / "none.json"):
            result = live.set_subtitle_preset("resolve", "project", timeline, {"style": "nao-existe"}, "safe_dir")
        self.assertFalse(result["success"])
        self.assertIn("Unknown caption style", result["error"])


if __name__ == "__main__":
    unittest.main()
