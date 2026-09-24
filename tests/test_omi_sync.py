import time

import pytest

from basira.assistant.memory import Memory
from basira.config import Config
from basira.omi.sync import OmiSync


class FakeResponse:
    def __init__(self, status=200):
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(str(self.status_code))


class FakeSession:
    def __init__(self, status=200):
        self.calls, self.status = [], status

    def post(self, url, **kw):
        self.calls.append((url, kw))
        return FakeResponse(self.status)


@pytest.fixture
def memory(tmp_path):
    m = Memory(str(tmp_path / "m.db"))
    now = time.time()
    for i, kind in enumerate(["scene", "read", "question", "answer"]):
        m.add(kind, f"{kind} text {i}", ts=now + i)
    yield m
    m.close()


@pytest.fixture(autouse=True)
def env(monkeypatch):
    for k, v in {"OMI_APP_ID": "app1", "OMI_APP_SECRET": "sk_x", "OMI_UID": "u1"}.items():
        monkeypatch.setenv(k, v)


def test_sync_sends_one_conversation_and_marks_rows(memory):
    http = FakeSession()
    s = OmiSync(memory, session=http)
    assert s.sync_once() == 4
    url, kw = http.calls[0]
    assert url == f"{Config.OMI_API_URL}/v2/integrations/app1/user/conversations"
    assert kw["params"] == {"uid": "u1"}
    assert kw["headers"]["Authorization"] == "Bearer sk_x"
    assert kw["json"]["text_source"] == "other_text"
    assert "read text 1" in kw["json"]["text"]
    assert s.sync_once(force=True) == 0          # nothing left
    assert memory.unsynced(Config.OMI_SYNC_KINDS) == []


def test_failed_sync_keeps_rows(memory):
    import requests
    s = OmiSync(memory, session=FakeSession(status=500))
    with pytest.raises(requests.HTTPError):
        s.sync_once()
    assert len(memory.unsynced(Config.OMI_SYNC_KINDS)) == 4


def test_small_batch_waits(memory, tmp_path):
    m = Memory(str(tmp_path / "small.db"))
    m.add("scene", "only one")
    assert OmiSync(m, session=FakeSession()).sync_once() == 0
    m.close()


def test_migrates_old_database(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE memories (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL,"
               " kind TEXT NOT NULL, text TEXT NOT NULL, objects TEXT DEFAULT '')")
    db.execute("INSERT INTO memories (ts, kind, text) VALUES (1, 'scene', 'old row')")
    db.commit(); db.close()
    m = Memory(str(path))
    assert [r[3] for r in m.unsynced(("scene",))] == ["old row"]
    m.close()
