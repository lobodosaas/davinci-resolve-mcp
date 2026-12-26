"""thumbnail_contact_sheet must show the frame it labels.

GetCurrentClipThumbnailImage returns the CLIP's thumbnail: every frame inside one
clip came back as the same image under a different timecode label (seen on Studio
21.1.1.10: frames 240..480 of a single clip, five identical thumbnails). With
ffmpeg present each sample is the viewer's frame exported at that playhead; the
clip thumbnail remains the fallback and says that it is not frame exact.
"""
import shutil
import tempfile
import unittest
from unittest import mock

import src.server as s


class _FakeResolve:
    def __init__(self):
        self.page = "edit"
        self.opened = []

    def GetCurrentPage(self):
        return self.page

    def OpenPage(self, page):
        self.opened.append(page)
        self.page = page
        return True


def _sheet(frames, *, exact, exact_rgb=None):
    tl = mock.Mock()
    tl.GetName.return_value = "TL"
    tl.GetCurrentTimecode.return_value = "01:00:00:00"
    tl.GetCurrentClipThumbnailImage.return_value = {"width": 2, "height": 2, "format": "RGB 8 bit", "data": "AAAA"}
    resolve = _FakeResolve()
    drawn = {}

    def draw(samples, **_):
        drawn["rgb"] = [sample["thumbnail_rgb"] for sample in samples]
        return 10, 10, b"png"

    root = {"success": True, "project_root": tempfile.mkdtemp(prefix="sheet_")}
    with mock.patch.object(s, "get_resolve", return_value=resolve), \
         mock.patch.object(s, "resolve_media_analysis_output_root", return_value=root), \
         mock.patch.object(s, "_timeline_frame_id_to_timecode", side_effect=lambda tl, f: (f"tc{f}", None)), \
         mock.patch.object(s, "_marker_display_frame", side_effect=lambda tl, f: 1000 + f), \
         mock.patch.object(s, "_contact_sheet_frame_exact", return_value=exact), \
         mock.patch.object(s, "_contact_sheet_exact_rgb", side_effect=exact_rgb) as exact_call, \
         mock.patch.object(s, "_thumbnail_raw_rgb", return_value=(2, 2, b"\x00" * 12)), \
         mock.patch.object(s, "_contact_sheet_png_bytes", side_effect=draw):
        out = s._timeline_thumbnail_contact_sheet(mock.Mock(), tl, {"frames": frames})
    return out, drawn.get("rgb"), exact_call, tl, resolve


class ContactSheetFrameExactTest(unittest.TestCase):
    def test_each_sample_is_the_exported_frame_at_its_own_playhead(self):
        out, rgb, exact_call, tl, resolve = _sheet(
            [240, 300], exact=True, exact_rgb=lambda proj, tl, frame: ((2, 2, bytes([frame % 256]) * 12), None))
        self.assertTrue(out.get("success"), out)
        self.assertEqual([call.args[2] for call in exact_call.call_args_list], [1240, 1300])
        self.assertEqual(rgb, [(2, 2, bytes([1240 % 256]) * 12), (2, 2, bytes([1300 % 256]) * 12)])
        self.assertTrue(out["frame_exact"])
        self.assertNotIn("warnings", out)
        self.assertEqual([sample["timecode"] for sample in out["samples"]], ["tc1240", "tc1300"])
        tl.GetCurrentClipThumbnailImage.assert_not_called()
        self.assertEqual(resolve.opened, [], "the export route needs no Color page")

    def test_a_frame_that_cannot_be_exported_is_reported_not_drawn(self):
        def exact_rgb(proj, tl, frame):
            return (None, "no video item under the playhead") if frame == 1300 else ((2, 2, b"\x01" * 12), None)

        out, rgb, _, tl, _ = _sheet([240, 300], exact=True, exact_rgb=exact_rgb)
        self.assertTrue(out.get("success"), out)
        self.assertEqual(len(rgb), 1)
        self.assertEqual(out["sample_count"], 1)
        self.assertEqual(out["samples"][1]["error"], "no video item under the playhead")
        tl.GetCurrentClipThumbnailImage.assert_not_called()

    def test_without_ffmpeg_the_clip_thumbnail_is_used_and_named_as_not_frame_exact(self):
        out, _, exact_call, tl, resolve = _sheet([240, 300], exact=False)
        self.assertTrue(out.get("success"), out)
        exact_call.assert_not_called()
        self.assertEqual(tl.GetCurrentClipThumbnailImage.call_count, 2)
        self.assertFalse(out["frame_exact"])
        self.assertIn("same image", out["warnings"][0])
        self.assertIn("ffmpeg", out["warnings"][0])
        self.assertEqual(resolve.opened, ["color", "edit"])


class ContactSheetExactRgbTest(unittest.TestCase):
    def test_export_refusal_comes_back_as_the_error_text(self):
        refusal = s._err("playhead unreadable", code="PLAYHEAD_UNREADABLE", category="precondition")
        with mock.patch.object(s, "_playhead_frame_export", return_value=refusal):
            self.assertEqual(s._contact_sheet_exact_rgb(mock.Mock(), mock.Mock(), 7), (None, "playhead unreadable"))

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_exported_still_is_scaled_to_the_sheet_width_as_raw_rgb(self):
        png = s._rgb_to_png_bytes(640, 360, bytes([200, 30, 30]) * (640 * 360))
        with mock.patch.object(s, "_playhead_frame_export", return_value=s.Image(data=png, format="png")) as export:
            (width, height, raw), error = s._contact_sheet_exact_rgb(mock.Mock(), mock.Mock(), 7)
        self.assertIsNone(error)
        self.assertEqual(export.call_args.args[2], {"frame": 7, "format": "png"})
        self.assertEqual((width, height), (s._CONTACT_SHEET_WIDTH, s._CONTACT_SHEET_WIDTH * 360 // 640))
        self.assertEqual(len(raw), width * height * 3)
        self.assertGreater(raw[0], 150)
        self.assertLess(raw[1], 80)


if __name__ == "__main__":
    unittest.main()


class ContactSheetRangeTest(unittest.TestCase):
    """start_seconds/end_seconds: look at one stretch, frames and captions together."""

    def timeline(self, fps="30", start=86400, end=86400 + 900, cues=()):
        tl = mock.Mock()
        tl.GetSetting.side_effect = lambda key: fps if key == "timelineFrameRate" else None
        tl.GetStartFrame.return_value = start
        tl.GetEndFrame.return_value = end
        tl.GetTrackCount.side_effect = lambda kind: 1 if kind == "subtitle" and cues else 0
        items = []
        for text, a, b in cues:
            item = mock.Mock()
            item.GetName.return_value, item.GetStart.return_value, item.GetEnd.return_value = text, start + a, start + b
            items.append(item)
        tl.GetItemListInTrack.return_value = items
        return tl

    def test_a_range_is_sampled_evenly_from_its_first_to_its_last_frame(self):
        samples, err = s._timeline_contact_sheet_samples(
            self.timeline(), {"start_seconds": 10, "end_seconds": 20, "max_samples": 4})
        self.assertIsNone(err)
        self.assertEqual([sample["frame"] for sample in samples], [300, 400, 499, 599])
        self.assertEqual({sample["source"] for sample in samples}, {"range"})

    def test_a_range_is_cut_to_the_timeline_and_defaults_to_its_ends(self):
        samples, _ = s._timeline_contact_sheet_samples(self.timeline(), {"start_seconds": 29, "max_samples": 2})
        self.assertEqual([sample["frame"] for sample in samples], [870, 899])
        samples, _ = s._timeline_contact_sheet_samples(self.timeline(), {"end_seconds": 0.1, "max_samples": 12})
        self.assertEqual([sample["frame"] for sample in samples], [0, 1, 2])

    def test_an_empty_or_backwards_range_is_refused(self):
        for params in ({"start_seconds": 20, "end_seconds": 10}, {"start_seconds": 31}, {"start_seconds": "x"}):
            with self.subTest(params=params):
                samples, err = s._timeline_contact_sheet_samples(self.timeline(), params)
                self.assertIsNone(samples)
                self.assertIn("error", err)

    def test_explicit_frames_win_over_a_range(self):
        samples, _ = s._timeline_contact_sheet_samples(self.timeline(), {"frames": [5], "start_seconds": 10})
        self.assertEqual([sample["frame"] for sample in samples], [5])

    def test_the_captions_in_the_range_come_back_in_seconds(self):
        tl = self.timeline(cues=[("antes", 0, 290), ("entra", 290, 330), ("dentro", 400, 450), ("depois", 600, 700)])
        found = s._contact_sheet_range_captions(tl, 10, 20)
        self.assertEqual(found, [{"text": "entra", "start_seconds": 9.667, "end_seconds": 11.0},
                                 {"text": "dentro", "start_seconds": 13.333, "end_seconds": 15.0}])
