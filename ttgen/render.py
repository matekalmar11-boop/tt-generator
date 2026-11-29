"""Render a time range of a video into a 1080x1920 (9:16) TikTok clip with ffmpeg."""

from __future__ import annotations

import subprocess
import textwrap
from pathlib import Path

W, H = 1080, 1920
FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
]
# TikTok's UI covers roughly the bottom 20 % and the right edge, so text sits above that.
HOOK_Y = 210
TAG_Y = H - 560
TEXT_BAND = 360  # 'split' layout: black band above the gameplay block, holds the hook
SPLIT_HOOK_Y = 150  # below TikTok's top tabs


def find_font(explicit: str | None = None) -> str:
    for cand in ([explicit] if explicit else []) + FONT_CANDIDATES:
        if cand and Path(cand).is_file():
            return cand
    raise FileNotFoundError("no bold font found - pass --font /path/to/font.ttf")


def _esc(value: str) -> str:
    """Escape a value for use inside an ffmpeg filter option."""
    return value.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def _background_layout(layout: str, facecam: tuple[int, int, int, int] | None, focus: float) -> str:
    """Filter graph from [0:v] to [base] (1080x1920, no text yet)."""
    if layout == "crop":
        return f"[0:v]scale=-2:{H},crop={W}:{H}:(in_w-{W})*{focus}:0[base]"
    if layout == "split":
        if not facecam:
            raise ValueError("layout 'split' needs --facecam X:Y:W:H (facecam region in source pixels)")
        fx, fy, fw, fh = facecam
        game_h = round(W * 9 / 16)  # 608 for a 16:9 source
        top = TEXT_BAND
        cam_h = H - top - game_h
        return (
            f"[0:v]split=2[g0][c0];"
            f"[g0]scale={W}:{game_h},pad={W}:{top + game_h}:0:{top}:black[g];"
            f"[c0]crop={fw}:{fh}:{fx}:{fy},scale={W}:{cam_h}:force_original_aspect_ratio=increase,"
            f"crop={W}:{cam_h}[c];"
            f"[g][c]vstack[base]"
        )
    # default: full 16:9 frame centred over a blurred, darkened copy of itself
    return (
        f"[0:v]split=2[a][b];"
        f"[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
        f"boxblur=40:6,eq=brightness=-0.12[bg];"
        f"[b]scale={W}:-2[fg];"
        f"[bg][fg]overlay=(W-w)/2:(H-h)/2[base]"
    )


def render_clip(
    src: str | Path,
    start: float,
    duration: float,
    out: str | Path,
    hook: str,
    tag: str,
    layout: str = "blur",
    facecam: tuple[int, int, int, int] | None = None,
    focus: float = 0.5,
    font: str | None = None,
    workdir: str | Path | None = None,
) -> Path:
    src, out = Path(src).resolve(), Path(out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    work = Path(workdir or out.parent / ".work").resolve()
    work.mkdir(parents=True, exist_ok=True)
    fontfile = _esc(find_font(font))

    # drawtext reads from files, so no quoting problems with ' : % in the hook
    hook_file, tag_file = work / f"{out.stem}.hook.txt", work / f"{out.stem}.tag.txt"
    tag_file.write_text(tag, encoding="utf-8")

    wrapped = textwrap.fill(hook.upper(), width=15)
    hook_file.write_text(wrapped, encoding="utf-8")
    fontsize = 82 if wrapped.count("\n") < 2 else 64  # long hooks shrink instead of overflowing
    hook_y = SPLIT_HOOK_Y if layout == "split" else HOOK_Y

    style = f"fontfile='{fontfile}':fontcolor=white:borderw=7:bordercolor=black@0.9:x=(w-text_w)/2"
    graph = (
        f"{_background_layout(layout, facecam, focus)};"
        f"[base]drawtext=textfile='{_esc(hook_file.name)}':fontsize={fontsize}:line_spacing=14:y={hook_y}:{style}:"
        f"enable='lt(t,4.5)',"
        f"drawtext=textfile='{_esc(tag_file.name)}':fontsize=70:y={TAG_Y}:{style}[txt];"
        # progress bar: a white strip sliding in from the left (drawbox can't see time)
        f"color=c=white@0.9:s={W}x12:r=30:d={duration:.3f}[bar];"
        f"[txt][bar]overlay=x='-w+w*t/{duration:.3f}':y=0[v]"
    )
    fade = max(duration - 0.4, 0)
    cmd = [
        "ffmpeg", "-y", "-v", "error", "-nostdin",
        "-ss", f"{start:.3f}", "-i", str(src), "-t", f"{duration:.3f}",
        "-filter_complex", graph,
        "-map", "[v]", "-map", "0:a?",
        "-af", f"loudnorm=I=-14:TP=-1.5:LRA=11,afade=t=in:d=0.05,afade=t=out:st={fade:.3f}:d=0.4",
        "-r", "30", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        "-profile:v", "high", "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
        "-movflags", "+faststart", str(out),
    ]
    # relative textfile names -> run inside the work dir
    res = subprocess.run(cmd, cwd=work, capture_output=True, text=True)
    if res.returncode:
        raise RuntimeError(f"ffmpeg render failed:\n{res.stderr[-1200:]}")
    return out
