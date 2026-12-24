import os
import time

from biflok import heartbeat


def test_worker_is_alive_only_after_a_recent_pass(tmp_path, monkeypatch):
    monkeypatch.setattr(heartbeat, "path", lambda: tmp_path / "beat")
    assert not heartbeat.alive()
    heartbeat.beat()
    assert heartbeat.alive()
    old = time.time() - heartbeat.STALE_SECONDS - 1
    os.utime(tmp_path / "beat", (old, old))
    assert not heartbeat.alive()


def test_an_unwritable_folder_does_not_stop_the_worker(tmp_path, monkeypatch):
    monkeypatch.setattr(heartbeat, "path", lambda: tmp_path / "missing" / "beat")
    heartbeat.beat()
    assert not heartbeat.alive()
