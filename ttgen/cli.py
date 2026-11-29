"""Command line: ``python -m ttgen run <twitch-vod-url | video file>``."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from . import detect, fetch, moments
from .captions import make_caption
from .moments import Moment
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
    p = argparse.ArgumentParser(prog="ttgen", description="Twitch VOD -> short vertical clips")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, helptext in (("run", "find moments and render clips"), ("detect", "only list the moments")):
        s = sub.add_parser(name, help=helptext)
        s.add_argument("source", help="Twitch VOD URL or local video file")
        s.add_argument("-n", "--count", type=int, default=10, help="number of clips (default 10)")
        s.add_argument("--min-len", type=float, default=8.0, help="seconds (default 8)")
        s.add_argument("--max-len", type=float, default=15.0, help="seconds (default 15)")
        s.add_argument("--lead", type=float, default=0.8, help="seconds before the action starts (default 0.8)")
        s.add_argument("--signal", choices=["auto", "clips", "audio"], default="auto",
                       help="clips = moments viewers clipped (Twitch URLs), audio = loudness only; auto = clips if any")
        s.add_argument("--start", type=parse_time, help="only use moments after this VOD time (e.g. 1:20:00)")
        s.add_argument("--end", type=parse_time, help="only use moments before this VOD time")
        s.add_argument("--chat", help="chat log JSON (TwitchDownloader export), audio signal only")
        s.add_argument("--workdir", default="work", help="downloads / cache (default ./work)")
        s.add_argument("--refresh-clips", action="store_true",
                       help="re-list viewer clips from Twitch even if a cached list exists (finds newer clips)")
        if name == "run":
            s.add_argument("-o", "--out", default="out", help="output folder (default ./out)")
            s.add_argument("--streamer", default="Marli", help="name for the caption hashtag")
            s.add_argument("--lang", choices=["de", "en"], default="de")
            s.add_argument("--tags", nargs="*", default=[], help="extra hashtags (without #)")
            s.add_argument("--layout", choices=["crop", "blur", "split"], default="crop")
            s.add_argument("--facecam", type=parse_box, help="X:Y:W:H of the facecam in the source (layout split)")
            s.add_argument("--focus", type=float, help="layout crop: fixed horizontal position 0..1 (default: auto)")
    return p


def audio_moments(audio: Path, args) -> list[Moment]:
    """Fallback without viewer clips: loudest reactions relative to the local baseline."""
    t0 = args.start or 0.0
    levels = detect.audio_levels(audio, args.start, args.end)
    chat = detect.load_chat_times(args.chat) if args.chat else None
    score = detect.combined_score(levels, chat, t0)
    cands = detect.pick_clips(score, levels, args.count * 2, min_len=6, max_len=30)
    out = []
    for c in cands:
        peak = c.peak + t0
        out.append(Moment(start=peak - 6, end=peak + 1, window=(max(peak - 6, 0), peak + 1), score=c.raw_score))
    return out


def find_moments(args, audio: Path, info: dict | None, vdir: Path) -> list[Moment]:
    found: list[Moment] = []
    if info and args.signal in ("auto", "clips"):
        print("Looking up viewer clips of this stream ...")
        vclips = moments.clips_for_vod(info, cache=vdir / "clip_list.json", refresh=args.refresh_clips)
        print(f"  {len(vclips)} clips were made while this VOD was live")
        if vclips:
            print("  locating each one in the VOD (audio match) ...")
            aligned = moments.align_clips(vclips, audio, int(info["timestamp"]), vdir / "clips")
            print(f"  {len(aligned)} located exactly")
            found = moments.group_moments(aligned)
    if not found:
        if args.signal == "clips":
            print("No viewer clips found for this VOD.")
            return []
        print("Analysing audio ...")
        found = audio_moments(audio, args)
    lo, hi = args.start or 0.0, args.end or float("inf")
    found = [m for m in found if m.window[0] >= lo - 5 and m.window[1] <= hi + 5]
    for m in found:
        moments.cut_action(m, audio, args.min_len, args.max_len, args.lead)
    args.generic_titles = moments.generic_titles(found)
    return moments.rank(found, args.count)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    workdir = Path(args.workdir)
    is_url = fetch.is_url(args.source)

    if is_url:
        info = fetch.vod_info(args.source)
        vdir = workdir / f"vod_{str(info.get('id', 'x')).lstrip('v')}"  # yt-dlp says 'v123', URLs say '123'
        audio = fetch.download_audio(args.source, vdir)
    else:
        info, vdir, audio = None, workdir / "local", Path(args.source)
        if not audio.is_file():
            print(f"file not found: {audio}", file=sys.stderr)
            return 2

    picked = find_moments(args, audio, info, vdir)
    if not picked:
        print("No moments found.")
        return 1

    print(f"\n{len(picked)} moments (best first):")
    for i, m in enumerate(picked, 1):
        who = f"{m.clippers} clipper(s), {m.views} views" if m.clips else "audio only"
        title = m.best_title(args.generic_titles) or ""
        print(f"  #{i:<2} {stamp(m.start)}  {m.duration:4.1f}s  climax {m.rise_db:+5.1f} dB  {who:28s} {title[:40]}")
    if args.cmd == "detect":
        return 0

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    manifest = []
    for i, m in enumerate(picked, 1):
        name = f"clip_{i:02d}_{stamp(m.start)}"
        src_clip = moments.best_source_clip(m) if is_url else None
        if src_clip:  # viewers' clip is 1440p, the VOD often only 720p
            src = fetch.download_clip(src_clip.url, vdir / "hq" / f"{src_clip.id}.mp4")
            ss, origin = m.start - src_clip.vod_start, f"viewer clip {src_clip.id}"
        elif is_url:
            pad = min(1.0, m.start)
            src = fetch.download_section(args.source, m.start - pad, m.end, vdir / "sections" / f"{name}.mp4")
            ss, origin = pad, "VOD"
        else:
            src, ss, origin = audio, m.start, "file"
        print(f"[{i}/{len(picked)}] {name}.mp4  ({origin})")
        path, focus = render_clip(src, ss, m.duration, out / f"{name}.mp4", args.layout, args.facecam, args.focus)

        cap = make_caption(args.streamer, m.hype, i - 1, args.lang, args.tags, title=m.best_title(args.generic_titles))
        (out / f"{name}.txt").write_text(cap["caption"] + "\n", encoding="utf-8")
        manifest.append({
            "file": path.name, "vod_start": round(m.start, 2), "vod_end": round(m.end, 2),
            "duration": round(m.duration, 2), "audio_jump_db": round(m.rise_db, 1), "hype": m.hype,
            "clippers": m.clippers, "viewer_clip_views": m.views,
            "viewer_titles": sorted({c.title for c in m.clips}), "render_source": origin,
            "crop_focus": round(focus, 3), "source": args.source, **cap,
        })

    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    (out / "captions.txt").write_text(
        "\n\n".join(f"{m['file']}\n{m['caption']}" for m in manifest) + "\n", encoding="utf-8"
    )
    print(f"\nDone: {len(manifest)} clips in {out}/ (manifest.json, captions.txt)")
    return 0
