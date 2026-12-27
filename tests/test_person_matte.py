"""Person cut-out with Robust Video Matting: media_pool(action="matte_person").

The model run needs a GPU, so it is exercised live. What is pinned here is
everything around it that decides whether the cut-out is right and safe:

- the frame size the model sees (auto downsample ratio),
- rotation and colour tags read from ffprobe (a phone clip is stored sideways;
  an untagged encode shifted colours by about two 8-bit levels on 2026-12-26),
- the float16 conversions, which use lookup tables for speed and must match the
  plain arithmetic,
- the recurrent states: frame N must receive the states frame N-1 returned,
- the action's guards: it never overwrites the source or an existing file, it
  names a missing model, and a dry run starts nothing.
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from src import server as s
from src.utils import person_matte as pm


class DownsampleRatioTest(unittest.TestCase):
    def test_vertical_full_hd_gives_the_measured_ratio(self):
        self.assertEqual(pm.auto_downsample_ratio(1080, 1920), 0.4)

    def test_small_video_is_not_enlarged(self):
        self.assertEqual(pm.auto_downsample_ratio(640, 360), 1.0)

    def test_larger_video_gets_a_smaller_ratio(self):
        self.assertEqual(pm.auto_downsample_ratio(1728, 3072), 0.25)


def _probe(**stream):
    base = {"width": 1920, "height": 1080, "r_frame_rate": "30/1", "nb_frames": "300"}
    base.update(stream)
    return {"streams": [base]}


class ParseProbeTest(unittest.TestCase):
    def test_plain_stream(self):
        info = pm.parse_probe(_probe())
        self.assertEqual((info["width"], info["height"]), (1920, 1080))
        self.assertEqual(info["fps"], "30/1")
        self.assertEqual(info["frames"], 300)

    def test_rotated_stream_swaps_width_and_height(self):
        info = pm.parse_probe(_probe(side_data_list=[{"rotation": -90}]))
        self.assertEqual((info["width"], info["height"]), (1080, 1920))

    def test_half_turn_keeps_width_and_height(self):
        info = pm.parse_probe(_probe(side_data_list=[{"rotation": 180}]))
        self.assertEqual((info["width"], info["height"]), (1920, 1080))

    def test_missing_frame_count_is_none(self):
        payload = _probe()
        del payload["streams"][0]["nb_frames"]
        self.assertIsNone(pm.parse_probe(payload)["frames"])

    def test_colour_tags_are_kept_and_unknown_is_dropped(self):
        info = pm.parse_probe(_probe(color_space="bt709", color_primaries="unknown",
                                     color_transfer="bt709"))
        self.assertEqual(info["color"], {"space": "bt709", "transfer": "bt709"})

    def test_no_video_stream_is_an_error(self):
        with self.assertRaises(ValueError):
            pm.parse_probe({"streams": []})


class ColourMatrixTest(unittest.TestCase):
    def test_tagged_sources(self):
        self.assertEqual(pm.colour_matrix({"space": "bt709"}), ("bt709", "bt709"))
        self.assertEqual(pm.colour_matrix({"space": "smpte170m"}), ("bt601", "smpte170m"))
        self.assertEqual(pm.colour_matrix({"space": "bt2020nc"}), ("bt2020", "bt2020nc"))

    def test_untagged_source_is_read_as_rec709(self):
        # Resolve reads an untagged HD file as Rec.709; both conversions must
        # use the same matrix or the cut-out no longer matches its source.
        self.assertEqual(pm.colour_matrix({}), ("bt709", "bt709"))


class ConversionTablesTest(unittest.TestCase):
    def test_model_input_matches_plain_arithmetic(self):
        frame = np.arange(2 * 3 * 3, dtype=np.uint8).reshape(2, 3, 3) * 14
        got = pm.to_model_input(frame)
        want = (frame.transpose(2, 0, 1)[None].astype(np.float32) / 255).astype(np.float16)
        self.assertEqual(got.dtype, np.float16)
        self.assertEqual(got.shape, (1, 3, 2, 3))
        self.assertTrue(got.flags["C_CONTIGUOUS"])
        np.testing.assert_array_equal(got, want)

    def test_rgba_matches_plain_arithmetic_and_clips(self):
        fgr = np.array([[[[0.0, 0.5]], [[1.0, 1.5]], [[-0.2, 0.25]]]], dtype=np.float16)
        pha = np.array([[[[0.0, 1.0]]]], dtype=np.float16)
        got = pm.to_rgba(fgr, pha)
        self.assertEqual(got.dtype, np.uint8)
        self.assertEqual(got.shape, (1, 2, 4))
        np.testing.assert_array_equal(got[0, 0], [0, 255, 0, 0])
        np.testing.assert_array_equal(got[0, 1], [128, 255, 64, 255])


class RecurrentStatesTest(unittest.TestCase):
    def test_each_frame_receives_the_states_of_the_one_before(self):
        seen = []

        def fake_model(src, rec, ratio):
            seen.append((src.shape, [float(r.flat[0]) for r in rec], float(ratio[0])))
            n = float(len(seen))
            out_rec = [np.full((1, 1, 1, 1), n * 10 + i, np.float16) for i in range(4)]
            fgr = np.zeros((1, 3, 2, 2), np.float16)
            pha = np.full((1, 1, 2, 2), 1.0, np.float16)
            return [fgr, pha, *out_rec]

        inputs = [pm.to_model_input(np.zeros((2, 2, 3), np.uint8))] * 3
        out = list(pm.matte_frames(inputs, fake_model, 0.4))

        self.assertEqual(len(out), 3)
        fgr, pha = out[0]
        self.assertEqual((fgr.shape, pha.shape), ((1, 3, 2, 2), (1, 1, 2, 2)))
        self.assertEqual(seen[0][1], [0.0, 0.0, 0.0, 0.0])
        self.assertEqual(seen[1][1], [10.0, 11.0, 12.0, 13.0])
        self.assertEqual(seen[2][1], [20.0, 21.0, 22.0, 23.0])
        self.assertAlmostEqual(seen[0][2], 0.4, places=6)


class StageThreadsTest(unittest.TestCase):
    def test_prefetch_keeps_order_and_ends(self):
        self.assertEqual(list(pm.prefetch(iter(range(20)), size=2)), list(range(20)))

    def test_prefetch_passes_on_a_failure_from_the_source(self):
        def broken():
            yield 1
            raise OSError("decoder died")

        it = pm.prefetch(broken())
        self.assertEqual(next(it), 1)
        with self.assertRaises(OSError):
            next(it)

    def test_writer_writes_every_frame_in_order(self):
        written = []
        pipe = mock.Mock()
        pipe.write.side_effect = lambda data: written.append(bytes(data))
        writer = pm.RgbaWriter(pipe, size=2)
        for value in (0.0, 1.0, 0.0):
            writer.put(np.zeros((1, 3, 1, 1), np.float16), np.full((1, 1, 1, 1), value, np.float16))
        writer.close()
        self.assertEqual(writer.frames, 3)
        self.assertEqual(written, [b"\x00\x00\x00\x00", b"\x00\x00\x00\xff", b"\x00\x00\x00\x00"])

    def test_writer_failure_reaches_the_caller_and_does_not_hang(self):
        pipe = mock.Mock()
        pipe.write.side_effect = BrokenPipeError("encoder died")
        writer = pm.RgbaWriter(pipe, size=1)
        frame = (np.zeros((1, 3, 1, 1), np.float16), np.zeros((1, 1, 1, 1), np.float16))
        with self.assertRaises(BrokenPipeError):
            for _ in range(10):
                writer.put(*frame)
            writer.close()


class ModelPathTest(unittest.TestCase):
    def test_environment_variable_wins(self):
        with mock.patch.dict(os.environ, {pm.MODEL_ENV: "/models/custom.onnx"}):
            self.assertEqual(pm.default_model_path(), Path("/models/custom.onnx"))

    def test_default_is_under_the_user_data_directory(self):
        env = {k: v for k, v in os.environ.items() if k not in (pm.MODEL_ENV, "XDG_DATA_HOME")}
        with mock.patch.dict(os.environ, env, clear=True):
            path = pm.default_model_path()
        self.assertEqual(path.name, pm.MODEL_FILENAME)
        self.assertEqual(path.parent.name, "models")
        self.assertEqual(path.parent.parent.name, "davinci-resolve-mcp")


class WorkerCommandTest(unittest.TestCase):
    def test_runs_the_module_file_isolated_with_the_chosen_interpreter(self):
        with mock.patch.dict(os.environ, {pm.PYTHON_ENV: "/opt/gpu/bin/python"}):
            cmd = pm.worker_command("/in.mov", "/out.mov", "/m.onnx", 0.4, allow_cpu=False)
        self.assertEqual(cmd[:2], ["/opt/gpu/bin/python", "-I"])
        self.assertEqual(Path(cmd[2]).name, "person_matte.py")
        self.assertEqual(cmd[cmd.index("--input") + 1], "/in.mov")
        self.assertEqual(cmd[cmd.index("--ratio") + 1], "0.4")
        self.assertNotIn("--allow-cpu", cmd)

    def test_overwrite_is_passed_on_only_when_asked(self):
        cmd = pm.worker_command("/in.mov", "/out.mov", "/m.onnx", None, overwrite=True)
        self.assertIn("--overwrite", cmd)
        self.assertNotIn("--ratio", cmd)

    @staticmethod
    def _worker(returncode, stdout="", stderr=""):
        proc = mock.Mock(returncode=returncode, pid=4242)
        proc.communicate.return_value = (stdout, stderr)
        return proc

    def test_worker_result_is_returned(self):
        proc = self._worker(0, json.dumps({"output": "/out.mov", "frames": 3}) + "\n")
        with mock.patch.object(pm.subprocess, "Popen", return_value=proc) as popen:
            res = pm.run_worker("/in.mov", "/out.mov", "/m.onnx", 0.4)
        self.assertEqual(res["frames"], 3)
        self.assertIs(popen.call_args.kwargs["stdin"], pm.subprocess.DEVNULL)

    def test_worker_error_is_raised_with_its_message(self):
        proc = self._worker(1, json.dumps({"error": "no GPU provider"}) + "\n")
        with mock.patch.object(pm.subprocess, "Popen", return_value=proc):
            with self.assertRaises(pm.MatteError) as ctx:
                pm.run_worker("/in.mov", "/out.mov", "/m.onnx", 0.4)
        self.assertIn("no GPU provider", str(ctx.exception))

    def test_missing_runtime_names_the_fix(self):
        proc = self._worker(1, stderr="ModuleNotFoundError: No module named 'onnxruntime'")
        with mock.patch.object(pm.subprocess, "Popen", return_value=proc):
            with self.assertRaises(pm.MatteError) as ctx:
                pm.run_worker("/in.mov", "/out.mov", "/m.onnx", 0.4)
        self.assertIn("onnxruntime-gpu", str(ctx.exception))
        self.assertIn(pm.PYTHON_ENV, str(ctx.exception))

    def test_a_worker_that_never_ends_is_stopped_with_its_children(self):
        proc = mock.Mock(returncode=-9, pid=4242)
        proc.communicate.side_effect = [pm.subprocess.TimeoutExpired("worker", 5), ("", "")]
        with mock.patch.object(pm.subprocess, "Popen", return_value=proc), \
             mock.patch.object(pm.os, "killpg", create=True) as killpg:
            with self.assertRaises(pm.MatteError) as ctx:
                pm.run_worker("/in.mov", "/out.mov", "/m.onnx", 0.4, timeout=5)
        killpg.assert_called_once_with(4242, pm.signal.SIGKILL)
        self.assertIn("5 s", str(ctx.exception))

    def test_an_interrupted_wait_stops_the_worker_too(self):
        proc = mock.Mock(returncode=-9, pid=4242)
        proc.communicate.side_effect = KeyboardInterrupt()
        with mock.patch.object(pm.subprocess, "Popen", return_value=proc), \
             mock.patch.object(pm.os, "killpg", create=True) as killpg:
            with self.assertRaises(KeyboardInterrupt):
                pm.run_worker("/in.mov", "/out.mov", "/m.onnx", 0.4)
        killpg.assert_called_once_with(4242, pm.signal.SIGKILL)
        proc.wait.assert_called_once()


class OutputFileTest(unittest.TestCase):
    """The run writes to a file it created and never removes one it did not."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.out = self.dir / "fala_matte.mov"

    def test_temp_file_is_new_beside_the_output_and_keeps_the_extension(self):
        other = self.dir / "fala_matte.partial.mov"
        other.write_bytes(b"someone else's file")
        first, second = pm.temp_output(self.out), pm.temp_output(self.out)
        self.assertEqual(first.parent, self.dir)
        self.assertEqual(first.suffix, ".mov")
        self.assertNotEqual(first, second)
        self.assertNotIn(other, (first, second))
        self.assertTrue(first.exists())
        self.assertEqual(other.read_bytes(), b"someone else's file")

    def test_publish_refuses_an_existing_output(self):
        self.out.write_bytes(b"older work")
        temp = pm.temp_output(self.out)
        temp.write_bytes(b"matte")
        with self.assertRaises(pm.MatteError):
            pm.publish(temp, self.out, overwrite=False)
        self.assertEqual(self.out.read_bytes(), b"older work")

    def test_publish_replaces_when_asked(self):
        self.out.write_bytes(b"older work")
        temp = pm.temp_output(self.out)
        temp.write_bytes(b"matte")
        pm.publish(temp, self.out, overwrite=True)
        self.assertEqual(self.out.read_bytes(), b"matte")
        self.assertFalse(temp.exists())


# ── the action ────────────────────────────────────────────────────────────────

class FakeClip:
    def __init__(self, uid, path):
        self._uid = uid
        self._path = path

    def GetUniqueId(self):
        return self._uid

    def GetName(self):
        return Path(self._path).name

    def GetClipProperty(self, key):
        return self._path if key == "File Path" else ""


class FakeFolder:
    def __init__(self, clips):
        self._clips = clips

    def GetClipList(self):
        return list(self._clips)

    def GetSubFolderList(self):
        return []


class FakeMP:
    def __init__(self, clips=()):
        self._root = FakeFolder(list(clips))
        self.imported = []

    def GetRootFolder(self):
        return self._root

    def ImportMedia(self, paths):
        self.imported.append(list(paths))
        return [FakeClip("new-1", paths[0])]


class MattePersonActionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.src = self.dir / "fala.mov"
        self.src.write_bytes(b"video")
        self.model = self.dir / "model.onnx"
        self.model.write_bytes(b"model")
        self.runs = []

    def _fake_worker(self, source, output, model, ratio, allow_cpu=False, overwrite=False,
                     timeout=None):
        self.runs.append((source, output, model, ratio))
        self.worker_kwargs = {"overwrite": overwrite, "timeout": timeout}
        Path(output).write_bytes(b"matte")
        return {"frames": 300, "width": 1080, "height": 1920, "fps": "30/1",
                "seconds": 20.0, "provider": "CUDAExecutionProvider",
                "downsample_ratio": 0.4, "output": output}

    def _call(self, params, mp=None, model=None):
        mp = mp or FakeMP()
        proj = mock.Mock()
        with mock.patch.object(s, "_check", return_value=(mock.Mock(), proj, None)), \
             mock.patch.object(s, "_get_mp", return_value=(mock.Mock(), proj, mp, None)), \
             mock.patch.object(s, "get_resolve", return_value=None), \
             mock.patch.object(s.person_matte, "default_model_path",
                               return_value=model or self.model), \
             mock.patch.object(s.person_matte, "run_worker", side_effect=self._fake_worker):
            return s.media_pool("matte_person", params), mp

    def test_cuts_out_a_file_and_imports_the_result(self):
        res, mp = self._call({"path": str(self.src)})
        out = str(self.dir / "fala_matte.mov")
        self.assertTrue(res.get("success"), res)
        self.assertEqual(res["output"], out)
        self.assertEqual(res["frames"], 300)
        self.assertEqual(mp.imported, [[out]])
        self.assertEqual(res["clip_id"], "new-1")
        self.assertEqual(self.runs[0][0], str(self.src))

    def test_media_pool_clip_is_resolved_to_its_file(self):
        mp = FakeMP([FakeClip("clip-7", str(self.src))])
        res, _ = self._call({"clip_id": "clip-7"}, mp=mp)
        self.assertTrue(res.get("success"), res)
        self.assertEqual(self.runs[0][0], str(self.src))

    def test_unknown_clip_id_runs_nothing(self):
        res, mp = self._call({"clip_id": "nope"})
        self.assertIn("error", res)
        self.assertEqual(self.runs, [])

    def test_import_can_be_skipped(self):
        res, mp = self._call({"path": str(self.src), "import_result": False})
        self.assertTrue(res.get("success"), res)
        self.assertEqual(mp.imported, [])
        self.assertNotIn("clip_id", res)

    def test_existing_output_is_never_overwritten_without_asking(self):
        out = self.dir / "fala_matte.mov"
        out.write_bytes(b"older work")
        res, _ = self._call({"path": str(self.src)})
        self.assertIn("error", res)
        self.assertEqual(self.runs, [])
        self.assertEqual(out.read_bytes(), b"older work")

    def test_existing_output_is_replaced_when_asked(self):
        out = self.dir / "fala_matte.mov"
        out.write_bytes(b"older work")
        res, _ = self._call({"path": str(self.src), "overwrite": True})
        self.assertTrue(res.get("success"), res)
        self.assertEqual(out.read_bytes(), b"matte")
        self.assertTrue(self.worker_kwargs["overwrite"])

    def test_worker_gets_a_time_limit(self):
        self._call({"path": str(self.src)})
        self.assertEqual(self.worker_kwargs["timeout"], pm.DEFAULT_TIMEOUT_SECONDS)
        self.assertFalse(self.worker_kwargs["overwrite"])
        self._call({"path": str(self.src), "output": str(self.dir / "b.mov"),
                    "timeout_seconds": 120})
        self.assertEqual(self.worker_kwargs["timeout"], 120.0)

    def test_output_equal_to_the_source_is_refused(self):
        res, _ = self._call({"path": str(self.src), "output": str(self.src), "overwrite": True})
        self.assertIn("error", res)
        self.assertEqual(self.runs, [])
        self.assertEqual(self.src.read_bytes(), b"video")

    def test_missing_source_is_refused(self):
        res, _ = self._call({"path": str(self.dir / "ausente.mov")})
        self.assertIn("error", res)
        self.assertEqual(self.runs, [])

    def test_missing_model_names_where_to_get_it(self):
        res, _ = self._call({"path": str(self.src)}, model=self.dir / "ausente.onnx")
        self.assertIn("error", res)
        self.assertIn(pm.MODEL_URL, json.dumps(res))
        self.assertIn("ausente.onnx", json.dumps(res))
        self.assertEqual(self.runs, [])

    def test_dry_run_starts_nothing(self):
        res, mp = self._call({"path": str(self.src), "dry_run": True})
        self.assertTrue(res.get("success"), res)
        self.assertTrue(res["would_matte"])
        self.assertEqual(res["output"], str(self.dir / "fala_matte.mov"))
        self.assertEqual(self.runs, [])
        self.assertEqual(mp.imported, [])

    def test_camel_case_dry_run_starts_nothing_either(self):
        # The hook reads dryRun as a dry run and skips the audit for it; the
        # handler must not then run for real.
        res, mp = self._call({"path": str(self.src), "dryRun": True})
        self.assertTrue(res.get("success"), res)
        self.assertTrue(res["would_matte"])
        self.assertEqual(self.runs, [])
        self.assertEqual(mp.imported, [])

    def test_time_limit_must_be_finite_and_bounded(self):
        for bad in ("inf", "nan", 0, -5, pm.MAX_TIMEOUT_SECONDS + 1, "abc"):
            res, _ = self._call({"path": str(self.src), "timeout_seconds": bad})
            self.assertIn("error", res, bad)
        self.assertEqual(self.runs, [])

    def test_path_or_clip_id_is_required(self):
        res, _ = self._call({})
        self.assertIn("error", res)
        self.assertEqual(self.runs, [])


if __name__ == "__main__":
    unittest.main()
