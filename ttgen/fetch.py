"""Getting media: local files pass straight through, URLs go through yt-dlp.

To avoid pulling a multi-GB VOD, URL mode downloads only the (small) audio-only
rendition for analysis and then fetches just the selected time ranges in video quality.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path


def is_url(source: str) -> bool:
    return source.startswith(("http://", "https://"))


def _ytdlp() -> list[str]:
    exe = shutil.which("yt-dlp")
    if not exe:
        raise RuntimeError("yt-dlp not found - `pip install yt-dlp`, or pass a local video file instead")
    return [exe, "--no-playlist", "--no-warnings", "-q", "--progress"]


def _fmt(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def download_audio(url: str, workdir: Path, start: float | None = None, end: float | None = None) -> Path:
    workdir.mkdir(parents=True, exist_ok=True)
    for old in workdir.glob("audio.*"):
        old.unlink()
    cmd = _ytdlp() + ["-f", "audio_only/ba/worst", "-o", str(workdir / "audio.%(ext)s")]
    if start is not None or end is not None:
        cmd += ["--download-sections", f"*{_fmt(start or 0)}-{_fmt(end) if end else 'inf'}"]
    subprocess.run(cmd + [url], check=True)
    files = sorted(workdir.glob("audio.*"))
    if not files:
        raise RuntimeError("yt-dlp produced no audio file")
    return files[0]


def download_section(url: str, start: float, end: float, out: Path) -> Path:
    """Download [start, end] of the VOD (video quality, max 1080p) to ``out``."""
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = _ytdlp() + [
        "-S", "res:1080",
        "--download-sections", f"*{_fmt(start)}-{_fmt(end + 1)}",
        "--force-keyframes-at-cuts",
        "--merge-output-format", "mp4",
        "-o", str(out.with_suffix("")) + ".%(ext)s",
    ]
    subprocess.run(cmd + [url], check=True)
    hits = sorted(out.parent.glob(out.stem + ".*"))
    hits = [h for h in hits if h.suffix in {".mp4", ".mkv", ".ts"}]
    if not hits:
        raise RuntimeError(f"yt-dlp produced no video for {_fmt(start)}-{_fmt(end)}")
    return hits[0]
