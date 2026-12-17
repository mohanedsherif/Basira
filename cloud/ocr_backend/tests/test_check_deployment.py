"""scripts/check_deployment.py with the network and the password prompt replaced."""

import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("check_deployment", Path(__file__).resolve().parents[1] / "scripts/check_deployment.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

READY = {"service": "basira-cloud-ocr", "ready": True, "configured": True, "problems": [], "model": "gpt-6-luna",
         "provider": {"state": "ok", "code": None}, "limit_reached": False,
         "limits": {"used_today": 0, "per_day": 300, "service_used_today": 0, "service_per_day": 200,
                    "spent_today_usd": 0.0, "budget_usd": 1.0}}


def fake(monkeypatch, status_reply, token="k7m2p-9xq4r-t8w3n-b6c5d"):
    seen = []

    def get(url, token=None, timeout=15):
        seen.append((url, token))
        return (200, {"ok": True}) if url.endswith("/healthz") else status_reply
    monkeypatch.setattr(check, "get", get)
    monkeypatch.setattr(check.getpass, "getpass", lambda prompt: token)
    return seen


def test_ready_service_passes_and_the_token_goes_only_to_status(monkeypatch, capsys):
    seen = fake(monkeypatch, (200, READY))
    assert check.main(["x", "https://basira.up.railway.app/"]) == 0
    assert seen == [("https://basira.up.railway.app/healthz", None),
                    ("https://basira.up.railway.app/api/v1/status", "k7m2p-9xq4r-t8w3n-b6c5d")]
    out = capsys.readouterr().out
    assert "READY" in out and "k7m2p" not in out


@pytest.mark.parametrize("reply", [
    (401, {"error": {"code": "unauthorized"}}),
    (200, {**READY, "ready": False, "configured": False, "problems": ["OPENAI_API_KEY is not set"]}),
    (200, {**READY, "ready": False, "provider": {"state": "error", "code": "provider_auth"}}),
    (200, {"something": "else"}),
])
def test_problems_fail_with_the_reason(monkeypatch, capsys, reply):
    fake(monkeypatch, reply)
    assert check.main(["x", "https://basira.up.railway.app"]) == 1


def test_plain_http_is_refused(monkeypatch):
    fake(monkeypatch, (200, READY))
    assert check.main(["x", "http://basira.up.railway.app"]) == 2
