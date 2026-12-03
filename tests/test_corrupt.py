"""Kaynakta bozuk veri: mp4'e çevirme yine de başarmalı (kullanıcının gördüğü hata)."""
import random
import shutil
import subprocess
import pytest

from kickindirici import hls, splitter
from kickindirici.paths import ffmpeg_path


def _corrupt_payload(data: bytearray, seed: int = 1, hits: int = 40) -> bytearray:
    """TS paket başlıklarını (0x47 senkron baytları) bozmadan içerik baytlarını bozar."""
    rnd = random.Random(seed)
    for _ in range(hits):
        pkt = rnd.randrange(20, len(data) // 188 - 2)
        start = pkt * 188 + 8
        for j in range(start, start + 100):
            data[j] = rnd.randrange(256)
    return data


@pytest.fixture(scope="module")
def corrupt_ts(tmp_path_factory):
    d = tmp_path_factory.mktemp("corrupt")
    src = d / "temiz.ts"
    subprocess.run([ffmpeg_path(), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=30",
                    "-f", "lavfi", "-i", "sine=f=440:sample_rate=48000", "-t", "40",
                    "-c:v", "libx264", "-preset", "ultrafast", "-g", "60", "-c:a", "aac", "-f", "mpegts", str(src)],
                   check=True)
    bad = d / "bozuk.ts"
    bad.write_bytes(_corrupt_payload(bytearray(src.read_bytes())))
    return bad


def test_remux_survives_corrupt_source(corrupt_ts, tmp_path):
    out = tmp_path / "x.mp4"
    used = hls.remux(str(corrupt_ts), str(out), ffmpeg_path())
    print("kullanılan strateji:", used)
    assert used in [n for n, _ in hls.REMUX_STRATEGIES]
    assert splitter.probe_duration(out) == pytest.approx(40, abs=1.5)
    streams = subprocess.run([ffmpeg_path().replace("ffmpeg", "ffprobe"), "-v", "error", "-show_entries",
                              "stream=codec_type", "-of", "csv=p=0", str(out)],
                             capture_output=True, text=True).stdout.split()
    assert sorted(streams) == ["audio", "video"]


def test_remux_falls_back_when_copy_fails(corrupt_ts, tmp_path, monkeypatch):
    monkeypatch.setattr(hls, "REMUX_STRATEGIES", (
        ("bozuk ayar", ["-c", "copy", "-bsf:v", "bu_filtre_yok"]),
        *hls.REMUX_STRATEGIES[1:]))
    out = tmp_path / "y.mp4"
    assert hls.remux(str(corrupt_ts), str(out), ffmpeg_path()) == "ses yeniden kodlanarak"
    assert splitter.probe_duration(out) == pytest.approx(40, abs=1.5)


def test_remux_reports_error_when_all_fail(tmp_path, monkeypatch):
    junk = tmp_path / "j.ts"
    junk.write_bytes(b"\x00" * 5000)
    with pytest.raises(RuntimeError, match="mp4'e çevrilemedi"):
        hls.remux(str(junk), str(tmp_path / "z.mp4"), ffmpeg_path())
    assert not (tmp_path / "z.mp4").exists()


def test_looks_like_ts():
    good = bytes([0x47] + [0] * 187) * 10
    assert hls.looks_like_ts(good)
    assert not hls.looks_like_ts(good[:-5])  # yarım gelmiş
    assert not hls.looks_like_ts(b"<html>403 Forbidden</html>" + b" " * 162)
    assert not hls.looks_like_ts(b"")


def test_fetch_segment_retries_broken_download(monkeypatch):
    good = bytes([0x47] + [0] * 187) * 4
    answers = [good[:-10], good]
    monkeypatch.setattr(hls, "fetch", lambda *a, **k: answers.pop(0))
    monkeypatch.setattr(hls.time, "sleep", lambda s: None)
    assert hls.fetch_segment("u") == good and not answers


def test_job_with_corrupt_segment_completes(hls_dir, http_root, tmp_path, monkeypatch):
    """Kullanıcının durumu: bir segmentte bozuk ses var -> iş yine 'Bitti' olmalı."""
    root, base, _ = http_root
    shutil.copytree(hls_dir, root, dirs_exist_ok=True)
    for i in (10, 11, 12):
        seg = root / "v" / f"seg{i:03d}.ts"
        seg.write_bytes(_corrupt_payload(bytearray(seg.read_bytes()), seed=i, hits=8))
    pl = hls.load_playlist(f"{base}/v/index.m3u8")
    out = tmp_path / "parca.mp4"
    hls.download_part(pl, list(range(len(pl.segments))), str(out), ffmpeg_path())
    assert splitter.probe_duration(out) == pytest.approx(200, abs=2)
