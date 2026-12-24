"""safemob.py must not put made-up data in the user's real database."""
import sys

import pytest
from test_contracts import ROOT

sys.path.insert(0, str(ROOT))
import safemob  # noqa: E402

URL = "postgresql://user:s3cret@db.example/x"


@pytest.mark.parametrize("demo,has_local,url,allowed,local", [
    (True, True, URL, False, True), (True, True, None, False, True), (True, True, URL, True, False),
    (True, False, URL, True, False), (False, True, URL, False, False), (False, False, None, False, True)])
def test_which_database_is_used(demo, has_local, url, allowed, local):
    assert safemob.use_local_database(demo, has_local, url, allowed) is local


@pytest.mark.parametrize("url,allowed", [(URL, False), (None, False), (None, True)])
def test_demo_refuses(url, allowed):
    with pytest.raises(SystemExit) as stopped:
        safemob.use_local_database(True, False, url, allowed)
    assert "--use-database-url" in str(stopped.value) and "s3cret" not in str(stopped.value)


def test_demo_stops_before_it_starts_anything(monkeypatch, tmp_path):
    (tmp_path / ".env").write_text("DATABASE_URL=" + URL + "\n", encoding="utf-8")
    monkeypatch.setattr(safemob, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(safemob, "LOCAL", tmp_path / ".local")
    monkeypatch.setattr(safemob.shutil, "which", lambda _: None)
    monkeypatch.setattr(safemob.subprocess, "run", lambda *_, **__: pytest.fail("started something"))
    monkeypatch.setattr(safemob.subprocess, "Popen", lambda *_, **__: pytest.fail("started something"))
    monkeypatch.setattr(sys, "argv", ["safemob.py", "demo", "--no-browser"])
    with pytest.raises(SystemExit) as stopped:
        safemob.main()
    assert "real database" in str(stopped.value)
