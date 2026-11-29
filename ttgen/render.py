"""Render a time range of a video into a clean 1080x1920 (9:16) clip - no text, no overlays."""

from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np

W, H = 1080, 1920
_PW, _PH = 160, 90  # probe resolution for auto-focus


def auto_focus(src: str | Path, start: float, duration: float, skip_top: float = 0.25) -> float:
    """Horizontal crop position (0 = left, 1 = right) that keeps the most movement in frame.

    Movement of people dominates a webcam/IRL stream; the top quarter is ignored because chat
    overlays and alerts usually live there. Falls back to the centre for (almost) static shots.
    """
    cmd = [
        "ffmpeg", "-v", "error", "-nostdin", "-ss", f"{start:.3f}", "-i", str(src), "-t", f"{duration:.3f}",
        "-vf", f"fps=5,scale={_PW}:{_PH},format=gray", "-f", "rawvideo", "-",
    ]
    raw = subprocess.run(cmd, capture_output=True).stdout
    frames = np.frombuffer(raw, dtype=np.uint8)
    if len(frames) < _PW * _PH * 3:
        return 0.5
    frames = frames[: len(frames) // (_PW * _PH) * _PW * _PH].reshape(-1, _PH, _PW).astype(np.float32)
    motion = np.abs(np.diff(frames, axis=0))[:, int(_PH * skip_top):, :].mean(axis=(0, 1))

    win = int(round(_PW * (9 / 16) / (16 / 9)))  # 9:16 window inside a 16:9 frame (~51 of 160 px)
    sums = np.convolve(motion, np.ones(win), mode="valid")
    if sums.max() < 1.5 * win:  # practically no movement
        return 0.5
    centres = (np.arange(len(sums)) + win / 2) / _PW
    sums = sums * (1 - 0.2 * np.abs(centres - 0.5))  # mild centre preference on ties
    return float(np.argmax(sums) / (_PW - win))


def _layout(layout: str, facecam: tuple[int, int, int, int] | None, focus: float) -> str:
    """Filter graph from [0:v] to [v] (1080x1920)."""
    if layout == "crop":
        return f"[0:v]scale=-2:{H},crop={W}:{H}:(in_w-{W})*{focus:.4f}:0,setsar=1[v]"
    if layout == "split":
        if not facecam:
            raise ValueError("layout 'split' needs --facecam X:Y:W:H (facecam region in source pixels)")
        fx, fy, fw, fh = facecam
        game_h = round(W * 9 / 16)
        cam_h = H - game_h
        return (
            f"[0:v]split=2[g0][c0];"
            f"[g0]scale={W}:{game_h}[g];"
            f"[c0]crop={fw}:{fh}:{fx}:{fy},scale={W}:{cam_h}:force_original_aspect_ratio=increase,"
            f"crop={W}:{cam_h}[c];"
            f"[g][c]vstack,setsar=1[v]"
        )
    # blur: full frame centred over a blurred, darkened copy of itself
    return (
        f"[0:v]split=2[a][b];"
        f"[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
        f"boxblur=40:6,eq=brightness=-0.12[bg];"
        f"[b]scale={W}:-2[fg];"
        f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1[v]"
    )


def render_clip(
    src: str | Path,
    start: float,
    duration: float,
    out: str | Path,
    layout: str = "crop",
    facecam: tuple[int, int, int, int] | None = None,
    focus: float | None = None,
) -> tuple[Path, float]:
    """Cut ``[start, start+duration]`` of ``src`` to 9:16. Returns (path, focus used)."""
    src, out = Path(src).resolve(), Path(out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    if focus is None:
        focus = auto_focus(src, start, duration) if layout == "crop" else 0.5
    fade = max(duration - 0.3, 0)
    cmd = [
        "ffmpeg", "-y", "-v", "error", "-nostdin",
        "-ss", f"{start:.3f}", "-i", str(src), "-t", f"{duration:.3f}",
        "-filter_complex", _layout(layout, facecam, focus),
        "-map", "[v]", "-map", "0:a?",
        "-af", f"loudnorm=I=-14:TP=-1.5:LRA=11,afade=t=in:d=0.03,afade=t=out:st={fade:.3f}:d=0.3",
        "-r", "30", "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
        "-profile:v", "high", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
        "-movflags", "+faststart", str(out),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode:
        raise RuntimeError(f"ffmpeg render failed:\n{res.stderr[-1200:]}")
    return out, focus
