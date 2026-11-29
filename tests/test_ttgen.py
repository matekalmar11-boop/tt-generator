import json
import shutil
import subprocess

import numpy as np
import pytest

from ttgen import detect, moments
from ttgen.align import ALIGN_SR, decode, locate
from ttgen.captions import make_caption
from ttgen.cli import parse_box, parse_time
from ttgen.moments import Moment, ViewerClip
from ttgen.render import auto_focus, render_clip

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


def vclip(id_, start, dur, title="x", views=1):
    return ViewerClip(id_, f"u/{id_}", title, dur, views, created=0, vod_start=start, match=0.9)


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


def test_caption_prefers_viewer_title():
    cap = make_caption("Marli", 100, 0, title="marli will bei 1.000.000")
    assert cap["hook"] == "marli will bei 1.000.000" and cap["caption"].startswith("marli will bei")


def test_locate_finds_offset_and_rejects_unrelated():
    rng = np.random.default_rng(1)
    hay = rng.standard_normal(ALIGN_SR * 60).astype(np.float32)
    needle = hay[ALIGN_SR * 23 + 400 : ALIGN_SR * 33] * 0.5 + 0.01 * rng.standard_normal(ALIGN_SR * 10 - 400)
    off, match = locate(needle.astype(np.float32), hay)
    assert abs(off - (23 + 400 / ALIGN_SR)) < 1e-3 and match > 0.9
    _, junk = locate(rng.standard_normal(ALIGN_SR * 10).astype(np.float32), hay)
    assert junk < 0.2


def test_group_and_rank_by_clippers():
    clips = [
        vclip("a", 100, 30, "jacke", 50), vclip("b", 105, 30, "jacke", 10), vclip("c", 110, 25, "lol", 3),  # 2 clippers
        vclip("d", 500, 60, "x", 5),                                                                   # 1 clipper
        vclip("e", 900, 30, "y", 30), vclip("f", 902, 30, "z", 30), vclip("g", 904, 30, "w", 30),   # 3 clippers
    ]
    ms = moments.group_moments(clips)
    assert len(ms) == 3
    first = next(m for m in ms if m.clips[0].id == "a")
    assert first.window == (110, 130)  # where all three overlap
    assert first.best_title() == "jacke"
    ranked = moments.rank(ms, 2)
    assert [m.clips[0].id for m in ranked] == ["e", "a"] and ranked[0].hype == 100


def test_rank_skips_overlapping_cuts_and_handles_audio_only():
    a = Moment(start=10, end=20, window=(10, 20), score=5)
    b = Moment(start=15, end=25, window=(15, 25), score=4)  # overlaps a
    c = Moment(start=40, end=50, window=(40, 50), score=1)
    assert [m.start for m in moments.rank([a, b, c], 5)] == [10, 40]


def test_best_source_clip_must_cover_the_cut():
    m = Moment(start=110, end=122, window=(110, 130), clips=[vclip("a", 100, 30, views=1), vclip("b", 111, 30, views=99)])
    assert moments.best_source_clip(m).id == "a"  # 'b' starts after the cut


def test_picks_never_overlap_and_respect_length_bounds():
    """Regression: windows shrank below min_len after snapping and were silently dropped."""
    hop = detect.HOP
    n = int(600 / hop)
    levels = np.full(n, -50.0)
    score = np.zeros(n)
    for t in (3, 100, 130, 300, 597):
        score[int(t / hop) - 4 : int(t / hop) + 6] = 10 + t % 7
    picks = detect.pick_clips(score, levels, count=10, min_len=20, max_len=45)
    assert len(picks) == 5
    spans = sorted((p.start, p.end) for p in picks)
    for (_, e1), (s2, _) in zip(spans, spans[1:]):
        assert e1 <= s2
    for p in picks:
        assert 0 <= p.start < p.peak < p.end <= 600
        assert 20 - 1e-6 <= p.duration <= 45 + 1e-6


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
    levels[::7] = -70.0
    assert detect.audio_score(levels).max() == 0


# ------------------------------------------------------------------ needs ffmpeg


@needs_ffmpeg
def test_cut_starts_right_before_the_action(tone_wav):
    """Burst at 80-85 s after near-silence: the cut opens right on it, not 15 s before."""
    m = Moment(start=0, end=0, window=(70, 90))
    moments.cut_action(m, tone_wav, min_len=8, max_len=15, lead=0.8)
    assert 79.5 <= m.start <= 80.0
    assert 8 <= m.duration <= 15
    assert m.rise_db > 10


@needs_ffmpeg
def test_cut_ignores_noise_gate_silence(tmp_path):
    """Talking with gated (digitally silent) pauses + one loud reaction at 40 s: the cut must open on the
    reaction, not on the first phrase after an arbitrary pause, and the jump must stay physical."""
    wav = tmp_path / "gated.wav"
    talk = "between(mod(t,4),0,2.5)"  # 2.5 s phrases, 1.5 s of exact silence
    ffmpeg("-f", "lavfi", "-i", f"anoisesrc=d=60:c=pink:a=0.05:r=16000,volume='{talk}*(1+5*between(t,40,43))':eval=frame",
           str(wav))
    m = Moment(start=0, end=0, window=(25, 50))
    moments.cut_action(m, wav)
    assert 39.6 <= m.start <= 40.1
    assert 0 < m.rise_db < 40


@needs_ffmpeg
def test_detects_known_bursts_in_order(tone_wav):
    levels = detect.audio_levels(tone_wav)
    picks = detect.pick_clips(detect.combined_score(levels), levels, count=5)
    assert len(picks) == 2
    first, second = sorted(picks, key=lambda p: p.start)
    assert first.start <= 30 and first.end >= 34
    assert second.start <= 80 and second.end >= 85
    assert first.hype >= second.hype


@needs_ffmpeg
def test_decode_and_locate_real_media(tone_wav):
    hay = decode(tone_wav)
    needle = decode(tone_wav, start=77.0, duration=10)
    off, match = locate(needle, hay)
    assert abs(off - 77.0) < 0.01 and match > 0.95


@needs_ffmpeg
def test_auto_focus_follows_movement(tmp_path):
    src = tmp_path / "left.mp4"
    ffmpeg(
        "-f", "lavfi", "-i", "color=c=gray:s=640x360:d=4:r=30",
        "-f", "lavfi", "-i", "color=c=white:s=60x120:d=4:r=30",
        "-filter_complex", "[0:v][1:v]overlay=x='40+30*sin(4*PI*t)':y=200", "-c:v", "libx264", "-preset", "ultrafast",
        str(src),
    )
    assert auto_focus(src, 0, 4) < 0.25  # person on the left -> crop moves left
    static = tmp_path / "static.mp4"
    ffmpeg("-f", "lavfi", "-i", "color=c=gray:s=640x360:d=3:r=30", "-c:v", "libx264", "-preset", "ultrafast", str(static))
    assert auto_focus(static, 0, 3) == 0.5


@needs_ffmpeg
@pytest.mark.parametrize("layout,extra", [("crop", {}), ("blur", {}), ("split", {"facecam": (400, 200, 200, 150)})])
def test_render_is_clean_1080x1920_with_audio(tiny_video, tmp_path, layout, extra):
    out, focus = render_clip(tiny_video, 1.0, 6.0, tmp_path / f"{layout}.mp4", layout=layout, **extra)
    info = json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height,duration,pix_fmt",
         "-of", "json", str(out)], capture_output=True, text=True, check=True).stdout)
    video = next(s for s in info["streams"] if s["codec_type"] == "video")
    audio = [s for s in info["streams"] if s["codec_type"] == "audio"]
    assert (video["width"], video["height"], video["pix_fmt"]) == (1080, 1920, "yuv420p")
    assert 5.8 <= float(video["duration"]) <= 6.2
    assert audio and 0 <= focus <= 1


@needs_ffmpeg
def test_split_requires_facecam(tiny_video, tmp_path):
    with pytest.raises(ValueError, match="facecam"):
        render_clip(tiny_video, 0, 3, tmp_path / "x.mp4", layout="split")


@needs_ffmpeg
def test_cli_detect_on_local_file_uses_audio(tone_wav, capsys):
    from ttgen.cli import main

    assert main(["detect", str(tone_wav), "-n", "3"]) == 0
    out = capsys.readouterr().out
    assert "2 moments" in out and "audio only" in out


def test_generic_clipper_titles_are_not_used_as_captions():
    farm = "petite streamerin reagiert"
    ms = [Moment(start=i * 100, end=i * 100 + 10, window=(i * 100, i * 100 + 10),
                 clips=[vclip(f"{i}a", i * 100, 30, farm, 50), vclip(f"{i}b", i * 100, 30, f"real {i}", 1)])
          for i in range(3)]
    generic = moments.generic_titles(ms)
    assert generic == {farm}
    assert ms[0].best_title(generic) == "real 0"
    assert ms[0].best_title() == farm  # without the filter the most viewed title wins
