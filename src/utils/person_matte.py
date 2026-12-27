"""Cut a person out of a video with Robust Video Matting (RVM).

Reads a video file, runs the RVM ONNX model on every frame and writes a new
ProRes 4444 file whose alpha channel is the person. The source file is only
read. No click and no mask is needed; the model handles people only.

This file is two things:

- a library the MCP server imports for the pure helpers and ``run_worker``;
- a script the worker interpreter runs (``python -I person_matte.py ...``).
  The model run happens in that separate process so the GPU memory is released
  when it ends, and so the interpreter that has ``onnxruntime`` can differ from
  the server's (``DAVINCI_RESOLVE_RVM_PYTHON``).

So this module imports nothing from the repository, and ``onnxruntime`` only
inside ``run``.

Measured on 2026-12-26 (RTX 3050 Laptop 4 GB, 1080x1920, 300 frames,
rvm_resnet50_fp16, Resolve open): 22 to 38 s in all, the model alone 15 to 21 s,
about 360 MiB of GPU memory. Frames go through 8-bit RGB, so a 10-bit source
loses depth in the cut-out. The model returns red about one 8-bit level lower
than it received; green and blue come back unchanged.
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

import numpy as np

MODEL_ENV = "DAVINCI_RESOLVE_RVM_MODEL"
PYTHON_ENV = "DAVINCI_RESOLVE_RVM_PYTHON"
MODEL_FILENAME = "rvm_resnet50_fp16.onnx"
MODEL_URL = (
    "https://github.com/PeterL1n/RobustVideoMatting/releases/download/v1.0.0/"
    + MODEL_FILENAME
)

# Longest side the model works at. 0.4 on a 1920 tall frame was measured; 0.25
# gave the same time and a similar matte.
_MODEL_SIDE = 768

# swscale's default conversion between YUV and RGB is a fast approximation. It
# read a Rec.709 ProRes frame about two 8-bit levels darker than Resolve shows
# it (158.9 against 161.0 on a face, measured 2026-12-26); with these flags the
# same frame reads 160.9. Both conversions use them.
_SWS_FLAGS = "accurate_rnd+full_chroma_int"

# ffprobe colour_space name -> (swscale matrix name, ffmpeg -colorspace tag).
_MATRICES = {
    "bt709": ("bt709", "bt709"),
    "smpte170m": ("bt601", "smpte170m"),
    "bt470bg": ("bt601", "bt470bg"),
    "bt2020nc": ("bt2020", "bt2020nc"),
    "bt2020c": ("bt2020", "bt2020c"),
}


class MatteError(RuntimeError):
    """The cut-out could not be produced; the message says why."""


def default_model_path() -> Path:
    env = os.environ.get(MODEL_ENV)
    if env:
        return Path(env).expanduser()
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "davinci-resolve-mcp" / "models" / MODEL_FILENAME


def auto_downsample_ratio(width: int, height: int) -> float:
    return round(min(1.0, _MODEL_SIDE / max(width, height)), 3)


def parse_probe(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Size as displayed, frame rate, frame count and colour tags of the video stream.

    ``payload`` is ``ffprobe -of json -show_streams -select_streams v:0``.
    ffmpeg rotates frames on decode, so a stream stored sideways is reported
    here with width and height swapped.
    """
    streams = payload.get("streams") or []
    if not streams:
        raise ValueError("no video stream")
    st = streams[0]
    width, height = int(st["width"]), int(st["height"])
    rotation = 0
    for side in st.get("side_data_list") or []:
        if "rotation" in side:
            rotation = int(float(side["rotation"]))
    if abs(rotation) % 180 == 90:
        width, height = height, width
    frames = st.get("nb_frames")
    color = {}
    for key, field in (("space", "color_space"), ("primaries", "color_primaries"),
                       ("transfer", "color_transfer")):
        value = st.get(field)
        if value and value != "unknown":
            color[key] = value
    return {
        "width": width,
        "height": height,
        "fps": st.get("r_frame_rate") or st.get("avg_frame_rate") or "30/1",
        "frames": int(frames) if frames and str(frames).isdigit() else None,
        "color": color,
    }


def colour_matrix(color: Dict[str, str]) -> Tuple[str, str]:
    """(swscale matrix, output tag) used for BOTH conversions.

    Reading with one matrix and writing with another shifts every colour: an
    untagged write of a Rec.709 source moved the cut-out about two 8-bit levels
    away from its source. An untagged source is read as Rec.709, as Resolve does.
    """
    return _MATRICES.get(color.get("space", ""), _MATRICES["bt709"])


# float16 arithmetic in numpy is slow, and the model is float16 on both ends.
# One table lookup per value replaces the conversion.
_U8_TO_HALF = (np.arange(256, dtype=np.float32) / 255.0).astype(np.float16)
_half_bits = np.arange(65536, dtype=np.uint16).view(np.float16).astype(np.float32)
_HALF_TO_U8 = (
    np.clip(np.nan_to_num(_half_bits, nan=0.0, posinf=1.0, neginf=0.0), 0.0, 1.0) * 255.0 + 0.5
).astype(np.uint8)
del _half_bits


def to_model_input(frame: np.ndarray) -> np.ndarray:
    """uint8 (H, W, 3) frame -> float16 (1, 3, H, W) in 0..1."""
    return np.take(_U8_TO_HALF, np.ascontiguousarray(frame.transpose(2, 0, 1)))[None]


def to_rgba(fgr: np.ndarray, pha: np.ndarray) -> np.ndarray:
    """Model outputs float16 (1, 3, H, W) and (1, 1, H, W) -> uint8 (H, W, 4)."""
    _, _, height, width = fgr.shape
    out = np.empty((height, width, 4), dtype=np.uint8)
    out[..., :3] = np.take(_HALF_TO_U8, np.ascontiguousarray(fgr[0]).view(np.uint16)).transpose(1, 2, 0)
    out[..., 3] = np.take(_HALF_TO_U8, np.ascontiguousarray(pha[0, 0]).view(np.uint16))
    return out


def matte_frames(
    model_inputs: Iterable[np.ndarray],
    run_model: Callable[[np.ndarray, List[np.ndarray], np.ndarray], Sequence[np.ndarray]],
    ratio: float,
) -> Iterator[Tuple[np.ndarray, np.ndarray]]:
    """Yield the model's (foreground, alpha) for each ``to_model_input`` frame.

    RVM is recurrent: ``run_model`` returns four states after the foreground
    and the alpha, and they are the input of the next frame. That is what keeps
    the edge steady over time.
    """
    rec = [np.zeros((1, 1, 1, 1), dtype=np.float16) for _ in range(4)]
    downsample = np.array([ratio], dtype=np.float32)
    for src in model_inputs:
        fgr, pha, *rec = run_model(src, rec, downsample)
        yield fgr, pha


# Reading and converting a frame, running the model, and converting and writing
# the result each take a similar time. Run in sequence they add up (39 s for
# 300 frames, measured); each stage on its own thread overlaps them. The numpy
# lookups and the model run release the interpreter lock.

_END = object()


class _Failure:
    def __init__(self, exc: BaseException):
        self.exc = exc


def prefetch(items: Iterable[Any], size: int = 4) -> Iterator[Any]:
    """Iterate ``items`` on another thread, at most ``size`` ahead."""
    pending: "queue.Queue[Any]" = queue.Queue(maxsize=size)

    def work():
        try:
            for item in items:
                pending.put(item)
            pending.put(_END)
        except BaseException as exc:  # handed to the consumer
            pending.put(_Failure(exc))

    threading.Thread(target=work, daemon=True).start()
    while True:
        item = pending.get()
        if item is _END:
            return
        if isinstance(item, _Failure):
            raise item.exc
        yield item


class RgbaWriter:
    """Convert (foreground, alpha) pairs to RGBA and write them, on another thread."""

    def __init__(self, pipe, size: int = 4):
        self._pipe = pipe
        self._pending: "queue.Queue[Any]" = queue.Queue(maxsize=size)
        self._error: Optional[BaseException] = None
        self.frames = 0
        self._thread = threading.Thread(target=self._work, daemon=True)
        self._thread.start()

    def _work(self):
        while True:
            item = self._pending.get()
            if item is _END:
                return
            if self._error is not None:
                continue  # keep draining so put() never blocks after a failure
            try:
                self._pipe.write(memoryview(to_rgba(*item)))
                self.frames += 1
            except BaseException as exc:
                self._error = exc

    def put(self, fgr: np.ndarray, pha: np.ndarray) -> None:
        if self._error is not None:
            raise self._error
        self._pending.put((fgr, pha))

    def close(self) -> None:
        self._pending.put(_END)
        self._thread.join()
        if self._error is not None:
            raise self._error


# ── worker side ───────────────────────────────────────────────────────────────

def probe_video(path: str) -> Dict[str, Any]:
    done = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_streams", "-of", "json", path],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        stdin=subprocess.DEVNULL,
    )
    if done.returncode != 0:
        raise MatteError(f"ffprobe could not read {path}: {done.stderr.strip()[-300:]}")
    try:
        return parse_probe(json.loads(done.stdout or "{}"))
    except ValueError as exc:
        raise MatteError(f"{path}: {exc}") from exc


def _read_frames(pipe, width: int, height: int) -> Iterator[np.ndarray]:
    size = width * height * 3
    while True:
        buf = pipe.read(size)
        if len(buf) < size:
            return
        yield np.frombuffer(buf, dtype=np.uint8).reshape(height, width, 3)


def temp_output(out_path: Path) -> Path:
    """A new, empty file beside ``out_path`` for ffmpeg to write the cut-out into.

    The name is unique and the file is created here, so nothing that already
    exists is written over or removed if the run fails.
    """
    fd, name = tempfile.mkstemp(prefix=out_path.stem + ".", suffix=out_path.suffix,
                                dir=str(out_path.parent))
    os.close(fd)
    umask = os.umask(0)
    os.umask(umask)
    os.chmod(name, 0o666 & ~umask)  # mkstemp makes it private; the result is an ordinary file
    return Path(name)


def publish(temp: Path, out_path: Path, overwrite: bool) -> None:
    """Move the finished file to ``out_path``; an existing one needs ``overwrite``."""
    if out_path.exists() and not overwrite:
        raise MatteError(f"output already exists: {out_path}")
    os.replace(temp, out_path)


def _tail(log) -> str:
    log.seek(0)
    return log.read().decode(errors="replace").strip()[-300:]


def run(source: str, output: str, model: str, ratio: Optional[float] = None,
        allow_cpu: bool = False, overwrite: bool = False) -> Dict[str, Any]:
    """Cut the person out of ``source`` into ``output`` (ProRes 4444 with alpha)."""
    import onnxruntime as ort

    started = time.time()
    info = probe_video(source)
    width, height = info["width"], info["height"]
    ratio = float(ratio) if ratio else auto_downsample_ratio(width, height)
    matrix, tag = colour_matrix(info["color"])

    session = ort.InferenceSession(model, providers=["CUDAExecutionProvider", "CPUExecutionProvider"])
    provider = session.get_providers()[0]
    if provider != "CUDAExecutionProvider" and not allow_cpu:
        raise MatteError(
            "the model did not load on the GPU (provider: %s). On the CPU the cut-out takes "
            "many times longer; pass allow_cpu to run it anyway." % provider
        )
    names = ["src", "r1i", "r2i", "r3i", "r4i", "downsample_ratio"]
    model_seconds = [0.0]

    def run_model(src, rec, downsample):
        t0 = time.time()
        out = session.run(None, dict(zip(names, [src, *rec, downsample])))
        model_seconds[0] += time.time() - t0
        return out

    out_path = Path(output)
    if out_path.exists() and not overwrite:
        raise MatteError(f"output already exists: {out_path}")
    partial = temp_output(out_path)
    # ffmpeg's messages go to files: an unread pipe fills up and stalls the run.
    decoder_log, encoder_log = tempfile.TemporaryFile(), tempfile.TemporaryFile()
    decoder = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-i", source, "-map", "0:v:0",
         "-vf", f"scale=in_color_matrix={matrix}:flags={_SWS_FLAGS},format=rgb24",
         "-f", "rawvideo", "-"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=decoder_log,
    )
    # The tags go on the frames (setparams): tags given only as encoder options
    # were dropped from the file for primaries and transfer.
    tags = f"setparams=colorspace={tag}"
    if "primaries" in info["color"]:
        tags += ":color_primaries=" + info["color"]["primaries"]
    if "transfer" in info["color"]:
        tags += ":color_trc=" + info["color"]["transfer"]
    encoder = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgba",
         "-s", f"{width}x{height}", "-r", info["fps"], "-i", "-",
         "-vf", f"scale=out_color_matrix={matrix}:out_range=tv:flags={_SWS_FLAGS},"
                f"format=yuva444p10le,{tags}",
         "-c:v", "prores_ks", "-profile:v", "4444", str(partial)],
        stdin=subprocess.PIPE, stderr=encoder_log,
    )

    frames = 0
    try:
        inputs = prefetch(to_model_input(f) for f in _read_frames(decoder.stdout, width, height))
        writer = RgbaWriter(encoder.stdin)
        for fgr, pha in matte_frames(inputs, run_model, ratio):
            writer.put(fgr, pha)
        writer.close()
        frames = writer.frames
        encoder.stdin.close()
        encoder_code, decoder_code = encoder.wait(), decoder.wait()
        if decoder_code != 0:
            raise MatteError("ffmpeg could not decode the source: " + _tail(decoder_log))
        if encoder_code != 0:
            raise MatteError("ffmpeg could not write the cut-out: " + _tail(encoder_log))
        if frames == 0:
            raise MatteError("the source has no video frames")
        publish(partial, out_path, overwrite)
    except BrokenPipeError as exc:
        encoder.wait()
        raise MatteError("ffmpeg stopped while writing the cut-out: " + _tail(encoder_log)) from exc
    finally:
        for proc in (decoder, encoder):
            if proc.poll() is None:
                proc.kill()
        if partial.exists():
            partial.unlink()
        decoder_log.close()
        encoder_log.close()

    return {
        "output": str(out_path),
        "frames": frames,
        "width": width,
        "height": height,
        "fps": info["fps"],
        "downsample_ratio": ratio,
        "provider": provider,
        "seconds": round(time.time() - started, 1),
        "model_seconds": round(model_seconds[0], 1),
        "color_matrix": matrix,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--ratio", type=float, default=None)
    parser.add_argument("--allow-cpu", action="store_true")
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = run(args.input, args.output, args.model, args.ratio, args.allow_cpu,
                     args.overwrite)
    except MatteError as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
    print(json.dumps(result))
    return 0


# ── server side ───────────────────────────────────────────────────────────────

def worker_command(source: str, output: str, model: str, ratio: Optional[float],
                   allow_cpu: bool = False, overwrite: bool = False) -> List[str]:
    python = os.environ.get(PYTHON_ENV) or sys.executable
    # -I: the worker must not pick up modules from this directory or PYTHONPATH.
    cmd = [python, "-I", str(Path(__file__).resolve()),
           "--input", source, "--output", output, "--model", model]
    if ratio:
        cmd += ["--ratio", str(ratio)]
    if allow_cpu:
        cmd.append("--allow-cpu")
    if overwrite:
        cmd.append("--overwrite")
    return cmd


# A stuck decoder or GPU driver must not hold the tool call forever.
DEFAULT_TIMEOUT_SECONDS = 3600.0
MAX_TIMEOUT_SECONDS = 86400.0


def _kill_group(proc) -> None:
    """Stop the worker and the ffmpeg processes it started."""
    try:
        if hasattr(os, "killpg"):
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except OSError:
        pass


def run_worker(source: str, output: str, model: str, ratio: Optional[float],
               allow_cpu: bool = False, overwrite: bool = False,
               timeout: Optional[float] = DEFAULT_TIMEOUT_SECONDS) -> Dict[str, Any]:
    """Run the cut-out in the worker interpreter and return its result."""
    proc = subprocess.Popen(
        worker_command(source, output, model, ratio, allow_cpu, overwrite),
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace",
        start_new_session=hasattr(os, "killpg"),  # own group, so the timeout reaches ffmpeg too
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        proc.communicate()
        raise MatteError(f"the cut-out did not finish in {timeout:.0f} s and was stopped")
    except BaseException:
        # Interrupted while waiting: do not leave the worker and ffmpeg running.
        _kill_group(proc)
        proc.wait()
        raise
    done = argparse.Namespace(returncode=proc.returncode, stdout=stdout, stderr=stderr)
    lines = [line for line in (done.stdout or "").splitlines() if line.strip()]
    payload: Dict[str, Any] = {}
    if lines:
        try:
            payload = json.loads(lines[-1])
        except ValueError:
            payload = {}
    if done.returncode == 0 and "output" in payload:
        return payload
    if "error" in payload:
        raise MatteError(payload["error"])
    stderr = (done.stderr or "").strip()
    if "No module named 'onnxruntime'" in stderr or "No module named 'numpy'" in stderr:
        raise MatteError(
            "the worker interpreter has no onnxruntime. Install onnxruntime-gpu in the "
            f"server's environment, or point {PYTHON_ENV} at an interpreter that has it."
        )
    raise MatteError("the cut-out worker failed: " + (stderr[-400:] or f"exit {done.returncode}"))


if __name__ == "__main__":
    sys.exit(main())
