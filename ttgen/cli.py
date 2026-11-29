"""Command line: ``python -m ttgen run <twitch-vod-url | video file>``."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from . import detect, fetch
from .captions import make_caption
from .render import render_clip


def parse_time(value: str) -> float:
    """'5400', '1:30:00', '90:00' or '1h30m' -> seconds."""
    value = value.strip().lower()
    if re.search(r"[hms]", value):
        m = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+(?:\.\d+)?)s)?", value)
        if not m or not any(m.groups()):
            raise argparse.ArgumentTypeError(f"bad time: {value!r}")
        h, mi, s = m.groups()
        return int(h or 0) * 3600 + int(mi or 0) * 60 + float(s or 0)
    try:
        parts = [float(p) for p in value.split(":")]
    except ValueError:
        raise argparse.ArgumentTypeError(f"bad time: {value!r}") from None
    if not 1 <= len(parts) <= 3:
        raise argparse.ArgumentTypeError(f"bad time: {value!r}")
    secs = 0.0
    for p in parts:
        secs = secs * 60 + p
    return secs


def parse_box(value: str) -> tuple[int, int, int, int]:
    try:
        x, y, w, h = (int(v) for v in value.split(":"))
    except ValueError:
        raise argparse.ArgumentTypeError("expected X:Y:W:H, e.g. 1500:700:420:380") from None
    return x, y, w, h


def stamp(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600:02d}h{s % 3600 // 60:02d}m{s % 60:02d}s"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ttgen", description="Twitch VOD -> TikTok highlight clips")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, helptext in (("run", "find highlights and render clips"), ("detect", "only list highlight candidates")):
        s = sub.add_parser(name, help=helptext)
        s.add_argument("source", help="Twitch VOD URL or local video file")
        s.add_argument("-n", "--count", type=int, default=8, help="number of clips (default 8)")
        s.add_argument("--min-len", type=float, default=20.0)
        s.add_argument("--max-len", type=float, default=45.0)
        s.add_argument("--start", type=parse_time, help="only analyse from here (e.g. 1:20:00)")
        s.add_argument("--end", type=parse_time, help="only analyse until here")
        s.add_argument("--chat", help="chat log JSON (TwitchDownloader export) as extra signal")
        s.add_argument("--workdir", default="work", help="downloads / temp files (default ./work)")
        if name == "run":
            s.add_argument("-o", "--out", default="out", help="output folder (default ./out)")
            s.add_argument("--streamer", default="Marli", help="name used in hooks and the #hashtag")
            s.add_argument("--lang", choices=["de", "en"], default="de")
            s.add_argument("--tags", nargs="*", default=[], help="extra hashtags (without #)")
            s.add_argument("--layout", choices=["blur", "crop", "split"], default="blur")
            s.add_argument("--facecam", type=parse_box, help="X:Y:W:H of the facecam in the source (layout split)")
            s.add_argument("--focus", type=float, default=0.5, help="layout crop: horizontal focus 0..1")
            s.add_argument("--font", help="bold .ttf for hook text")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    workdir = Path(args.workdir)
    offset = args.start or 0.0

    # ---- 1. analysis media
    if fetch.is_url(args.source):
        print("Downloading audio-only rendition for analysis ...")
        analysis_src = fetch.download_audio(args.source, workdir, args.start, args.end)
        t0, t1 = 0.0, None  # section already trimmed by yt-dlp
    else:
        analysis_src = Path(args.source)
        if not analysis_src.is_file():
            print(f"file not found: {analysis_src}", file=sys.stderr)
            return 2
        t0, t1 = args.start, args.end

    # ---- 2. detect
    print("Analysing audio ...")
    levels = detect.audio_levels(analysis_src, t0, t1)
    chat = detect.load_chat_times(args.chat) if args.chat else None
    score = detect.combined_score(levels, chat, offset)
    clips = detect.pick_clips(score, levels, args.count, args.min_len, args.max_len)
    if not clips:
        print("No highlights found (too quiet / too uniform?).")
        return 1
    for c in clips:  # relative -> absolute VOD time
        c.start, c.end, c.peak = c.start + offset, c.end + offset, c.peak + offset
    clips.sort(key=lambda c: -c.raw_score)

    print(f"\n{len(clips)} candidates (hype is relative to the best moment of this VOD):")
    for i, c in enumerate(clips, 1):
        print(f"  #{i}  {stamp(c.start)} - {stamp(c.end)}  ({c.duration:4.1f}s)  peak {stamp(c.peak)}  hype {c.hype}")
    if args.cmd == "detect":
        return 0

    # ---- 3. render
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    manifest = []
    for i, c in enumerate(clips, 1):
        cap = make_caption(args.streamer, c.hype, i - 1, args.lang, args.tags)
        name = f"clip_{i:02d}_hype{c.hype}_{stamp(c.start)}"
        if fetch.is_url(args.source):
            pad = min(1.0, c.start)
            print(f"[{i}/{len(clips)}] downloading {stamp(c.start)} - {stamp(c.end)} ...")
            src = fetch.download_section(args.source, c.start - pad, c.end, workdir / f"{name}_src.mp4")
            ss = pad
        else:
            src, ss = analysis_src, c.start
        print(f"[{i}/{len(clips)}] rendering {name}.mp4 - \"{cap['hook']}\"")
        path = render_clip(
            src, ss, c.duration, out / f"{name}.mp4", cap["hook"], cap["watermark"],
            args.layout, args.facecam, args.focus, args.font, workdir=workdir / "text",
        )
        (out / f"{name}.txt").write_text(cap["caption"] + "\n", encoding="utf-8")
        manifest.append({
            "file": path.name, "vod_start": c.start, "vod_end": c.end, "peak": c.peak,
            "hype": c.hype, "source": args.source, **cap,
        })

    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    (out / "captions.txt").write_text(
        "\n\n".join(f"{m['file']}\n{m['caption']}" for m in manifest) + "\n", encoding="utf-8"
    )
    print(f"\nDone: {len(manifest)} clips in {out}/ (manifest.json, captions.txt)")
    return 0
