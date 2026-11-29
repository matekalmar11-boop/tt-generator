import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from ttgen import detect
from ttgen.captions import make_caption
from ttgen.cli import parse_box, parse_time
from ttgen.render import render_clip

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-nostdin", *args], check=True)


@pytest.fixture(scope="module")
def tone_wav(tmp_path_factory):
    """120 s of quiet pink noise with loud bursts at 30-34 s and 80-85 s (the second a bit quieter)."""
    out = tmp_path_factory.mktemp("media") / "bursts.wav"
    ffmpeg(
        "-f", "lavfi", "-i", "anoisesrc=d=120:c=pink:a=0.02:r=16000",
        "-f", "lavfi", "-i", "anoisesrc=d=120:c=white:a=0.6:r=16000,"
        "volume='between(t,30,34)+0.6*between(t,80,85)':eval=frame",
        "-filter_complex", "[0:a][1:a]amix=inputs=2:duration=first:normalize=0", str(out),
    )
    return out


@pytest.fixture(scope="module")
def tiny_video(tmp_path_factory):
    out = tmp_path_factory.mktemp("media") / "tiny.mp4"
    ffmpeg(
        "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=10",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=10",
        "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(out),
    )
    return out


# ------------------------------------------------------------------ pure python


def test_parse_time():
    assert parse_time("90") == 90
    assert parse_time("1:30") == 90
    assert parse_time("1:02:03") == 3723
    assert parse_time("1h2m3s") == 3723
    assert parse_time("45m") == 2700
    with pytest.raises(Exception):
        parse_time("soon")


def test_parse_box():
    assert parse_box("1500:700:420:380") == (1500, 700, 420, 380)
    with pytest.raises(Exception):
        parse_box("1,2,3,4")


def test_caption_leads_with_streamer_tag_and_dedupes():
    cap = make_caption("Marli", hype=100, index=0, extra_tags=["marli", "#Gaming", "fyp"])
    assert cap["hashtags"][0] == "#Marli"
    assert [t.lower() for t in cap["hashtags"]].count("#marli") == 1
    assert len(cap["hashtags"]) <= 7
    assert "Marli" in cap["hook"] and cap["caption"].endswith(" ".join(cap["hashtags"]))
    assert "watermark" not in cap  # the hashtag belongs in the caption, never burned into the video


def test_picks_never_overlap_and_respect_length_bounds():
    """Regression: windows shrank below min_len after snapping and were silently dropped."""
    hop = detect.HOP
    n = int(600 / hop)
    levels = np.full(n, -50.0)
    score = np.zeros(n)
    for t in (3, 100, 130, 300, 597):  # incl. media edges and close neighbours
        score[int(t / hop) - 4 : int(t / hop) + 6] = 10 + t % 7
    picks = detect.pick_clips(score, levels, count=10, min_len=20, max_len=45)
    assert len(picks) == 5
    spans = sorted((p.start, p.end) for p in picks)
    for (_, e1), (s2, _) in zip(spans, spans[1:]):
        assert e1 <= s2
    for p in picks:
        assert 0 <= p.start < p.peak < p.end <= 600
        assert 20 - 1e-6 <= p.duration <= 45 + 1e-6
    assert max(p.hype for p in picks) == 100


def test_chat_spike_raises_score(tmp_path):
    hop = detect.HOP
    n = int(300 / hop)
    chat = tmp_path / "chat.json"
    times = sorted(list(np.linspace(0, 300, 150)) + [200 + i * 0.1 for i in range(120)])
    chat.write_text(json.dumps({"comments": [{"content_offset_seconds": t} for t in times]}))
    s = detect.chat_score(detect.load_chat_times(chat), n)
    assert 195 <= np.argmax(s) * hop <= 215


def test_silence_is_not_a_highlight():
    levels = np.full(400, -80.0)
    levels[::7] = -70.0  # wobble inside digital silence
    assert detect.audio_score(levels).max() == 0


# ------------------------------------------------------------------ needs ffmpeg


@needs_ffmpeg
def test_detects_known_bursts_in_order(tone_wav):
    levels = detect.audio_levels(tone_wav)
    assert abs(len(levels) * detect.HOP - 120) < 1
    picks = detect.pick_clips(detect.combined_score(levels), levels, count=5)
    assert len(picks) == 2
    first, second = sorted(picks, key=lambda p: p.start)
    assert first.start <= 30 and first.end >= 34
    assert second.start <= 80 and second.end >= 85
    assert first.hype >= second.hype  # louder burst ranks higher
    assert picks[0].hype == 100


@needs_ffmpeg
@pytest.mark.parametrize("layout,extra", [("blur", {}), ("crop", {}), ("split", {"facecam": (400, 200, 200, 150)})])
def test_render_is_1080x1920_with_audio(tiny_video, tmp_path, layout, extra):
    # hook with characters that break naive drawtext quoting
    out = render_clip(
        tiny_video, 1.0, 6.0, tmp_path / f"{layout}.mp4", "It's 100%: nicht schlecht, oder?",
        layout=layout, workdir=tmp_path / "w", **extra,
    )
    info = json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height,duration,pix_fmt",
         "-of", "json", str(out)], capture_output=True, text=True, check=True).stdout)
    video = next(s for s in info["streams"] if s["codec_type"] == "video")
    audio = [s for s in info["streams"] if s["codec_type"] == "audio"]
    assert (video["width"], video["height"], video["pix_fmt"]) == (1080, 1920, "yuv420p")
    assert 5.8 <= float(video["duration"]) <= 6.2
    assert audio


@needs_ffmpeg
def test_split_requires_facecam(tiny_video, tmp_path):
    with pytest.raises(ValueError, match="facecam"):
        render_clip(tiny_video, 0, 3, tmp_path / "x.mp4", "hi", layout="split", workdir=tmp_path / "w")


@needs_ffmpeg
def test_cli_end_to_end(tone_wav, tmp_path, capsys):
    """Audio-only file in -> clips would need video, so only 'detect' is run on it."""
    from ttgen.cli import main

    assert main(["detect", str(tone_wav), "-n", "3"]) == 0
    out = capsys.readouterr().out
    assert "2 candidates" in out and "hype 100" in out
