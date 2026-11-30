"""Gerçek waitress sunucusu: bağlantı başına büyük gönderme arabelleği ve dosya servisi."""
import os
import threading
import time
import urllib.request

import pytest
from waitress.channel import HTTPChannel

from kickindirici import jobs
from kickindirici.config import Config
from kickindirici.web import SEND_BUFFER, AppState, create_app, make_server

SIZE = 64 * 1024 * 1024


@pytest.fixture
def served(tmp_path, monkeypatch):
    cfg = Config(tmp_path / "c.json")
    cfg.update(download_dir=str(tmp_path / "dl"))
    data = os.urandom(1024 * 1024) * (SIZE // (1024 * 1024))

    def proc(ctx):
        d = ctx.manager.download_dir() / f"x [{ctx.job.id}]"
        d.mkdir(parents=True)
        (d / "buyuk.mp4").write_bytes(data)
        ctx.update(dir=str(d), files=jobs.list_files(d))

    m = jobs.JobManager(tmp_path / "j.json", cfg.download_dir, proc)
    m.start()
    j = m.add("https://kick.com/x", 0)
    for _ in range(200):
        if m.get(j.id).status == jobs.DONE:
            break
        time.sleep(0.02)
    seen = []
    orig = HTTPChannel.__init__

    def spy(self, *a, **kw):
        orig(self, *a, **kw)
        seen.append(self.sendbuf_len)
    monkeypatch.setattr(HTTPChannel, "__init__", spy)
    srv = make_server(create_app(AppState(cfg, m, None, 0)), "127.0.0.1", 0, threads=4)
    threading.Thread(target=srv.run, daemon=True).start()
    yield f"http://127.0.0.1:{srv.effective_port}/f/{j.id}/buyuk.mp4", data, seen
    srv.close()
    m.stop()


def test_large_send_buffer_per_connection(served):
    url, data, seen = served
    t = time.time()
    with urllib.request.urlopen(url + "?dl=1", timeout=60) as r:
        got = r.read()
    dt = time.time() - t
    assert got == data
    assert seen, "bağlantı açılmadı"
    # Windows 4 MB'ı olduğu gibi uygular; Linux çekirdeği wmem_max ile sınırlayabilir.
    minimum = SEND_BUFFER if os.name == "nt" else 200 * 1024
    assert seen[-1] >= minimum, f"SO_SNDBUF {seen[-1]} bayt"
    print(f"\nyerel aktarım: {SIZE / dt / 1e6:.0f} MB/sn, SO_SNDBUF={seen[-1]}")


def test_range_still_works_on_real_server(served):
    url, data, _ = served
    req = urllib.request.Request(url, headers={"Range": "bytes=1000000-1999999"})
    with urllib.request.urlopen(req, timeout=30) as r:
        assert r.status == 206
        assert r.read() == data[1000000:2000000]
