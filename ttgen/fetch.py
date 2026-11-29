"""Getting media: local files pass straight through, URLs go through yt-dlp.

To avoid pulling a multi-GB VOD, URL mode downloads only the (small) audio-only
rendition for analysis and then fetches just the selected time ranges in video quality.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path


def is_url(source: str) -> bool:
    return source.startswith(("http://", "https://"))


def _ytdlp() -> list[str]:
    exe = shutil.which("yt-dlp")
    if not exe:
        raise RuntimeError("yt-dlp not found - `pip install yt-dlp`, or pass a local video file instead")
    return [exe, "--no-playlist", "--no-warnings", "-q", "--no-progress"]


def _fmt(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def download_audio(url: str, workdir: Path, start: float | None = None, end: float | None = None) -> Path:
    workdir.mkdir(parents=True, exist_ok=True)
    if start is None and end is None:  # full audio is cached between runs
        done = [p for p in workdir.glob("audio.*") if p.suffix not in (".part", ".ytdl")]
        if done:
            return done[0]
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


def vod_info(url: str) -> dict:
    """yt-dlp metadata of a VOD (needs: timestamp = stream start, duration, channel)."""
    res = subprocess.run(_ytdlp() + ["-j", "--skip-download", url], capture_output=True, text=True, check=True)
    info = json.loads(res.stdout.strip().splitlines()[-1])
    info.setdefault("channel", info.get("uploader_id") or info.get("uploader"))
    return info


def clip_range_for(vod_start_ts: int) -> str:
    """Smallest Twitch clip-list range that still reaches back to the VOD.
    ('24hr' is not used: Twitch returns only a handful of clips for it.)"""
    age_days = (time.time() - vod_start_ts) / 86400
    return "7d" if age_days < 6.5 else "30d" if age_days < 29 else "all"


def list_clips(channel: str, range_: str = "7d") -> list[dict]:
    url = f"https://www.twitch.tv/{channel}/clips?filter=clips&range={range_}"
    res = subprocess.run(_ytdlp() + ["--flat-playlist", "-J", url], capture_output=True, text=True, check=True)
    return json.loads(res.stdout).get("entries") or []


def download_clip(url: str, out: Path, fmt: str = "1440/720/best") -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists() and out.stat().st_size > 0:
        return out
    subprocess.run(_ytdlp() + ["-f", fmt, "-o", str(out), url], check=True, capture_output=True)
    return out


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
