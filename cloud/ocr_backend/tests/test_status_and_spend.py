"""Readiness endpoint (the app's indicator) and the service-wide daily ceilings (spending control).
OpenAI is the FakeOpenAI stand-in from test_service.py: nothing here calls a real API."""

from types import SimpleNamespace

import httpx2
import openai
import pytest

from basira_cloud_ocr.app import ApiFailure, ProviderCheck, SpendGuard
from basira_cloud_ocr.settings import Settings, from_env
from test_service import AUTH, FakeOpenAI, _request, post, service, settings


class FakeModels:
    def __init__(self, error=None):
        self.error, self.calls = error, 0

    def retrieve(self, model):
        self.calls += 1
        if self.error:
            raise self.error
        return SimpleNamespace(id=model)


def with_models(fake, error=None):
    fake.models = FakeModels(error)
    return fake


# ── GET /api/v1/status ────────────────────────────────────────────────────────

def test_status_needs_the_phone_token():
    client, _ = service(with_models(FakeOpenAI()))
    assert client.get("/api/v1/status").status_code == 401
    assert client.get("/api/v1/status", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_status_reports_ready_limits_and_checks_the_key_for_free():
    fake = with_models(FakeOpenAI())
    client, _ = service(fake)
    body = client.get("/api/v1/status", headers=AUTH).json()
    assert body["service"] == "basira-cloud-ocr" and body["ready"] is True and body["configured"] is True
    assert body["provider"]["state"] == "ok" and body["model"] == "gpt-6-luna"
    assert body["limits"]["used_today"] == 0 and body["limits"]["service_used_today"] == 0
    assert fake.calls == [] and fake.models.calls == 1          # no paid call, one free check
    client.get("/api/v1/status", headers=AUTH)
    assert fake.models.calls == 1                                # cached
    assert "sk-" not in client.get("/api/v1/status", headers=AUTH).text


def test_status_counts_readings():
    client, _ = service(with_models(FakeOpenAI()))
    assert post(client).status_code == 200
    limits = client.get("/api/v1/status", headers=AUTH).json()["limits"]
    assert limits["used_today"] == 1 and limits["service_used_today"] == 1 and limits["spent_today_usd"] > 0


@pytest.mark.parametrize("error, code", [
    (lambda: openai.AuthenticationError("Incorrect API key provided: sk-test-not-real",
                                        response=httpx2.Response(401, request=_request()), body=None), "provider_auth"),
    (lambda: openai.NotFoundError("no such model", response=httpx2.Response(404, request=_request()), body=None),
     "model_unavailable"),
    (lambda: openai.APIConnectionError(request=_request()), "provider_unreachable"),
    (lambda: RuntimeError("other"), "provider_error"),
])
def test_status_names_a_provider_problem_without_details(error, code):
    client, _ = service(with_models(FakeOpenAI(), error()))
    reply = client.get("/api/v1/status", headers=AUTH)
    body = reply.json()
    assert reply.status_code == 200 and body["ready"] is False
    assert body["provider"] == {"state": "error", "code": code, "checked_s_ago": 0}
    assert "sk-" not in reply.text and "Incorrect" not in reply.text


def test_status_of_an_unconfigured_service_says_why_and_calls_nothing():
    fake = with_models(FakeOpenAI())
    client, _ = service(fake, openai_api_key="")
    body = client.get("/api/v1/status", headers=AUTH).json()
    assert body["ready"] is False and body["configured"] is False
    assert any("OPENAI_API_KEY" in p for p in body["problems"])
    assert fake.models.calls == 0


def test_provider_check_retries_a_failure_sooner_than_a_success():
    now = [0.0]
    models = FakeModels(RuntimeError("down"))
    check = ProviderCheck(lambda: SimpleNamespace(models=models), "m", ok_ttl=300, fail_ttl=30, clock=lambda: now[0])
    assert check()["state"] == "error"
    now[0] = 10
    assert check()["checked_s_ago"] == 10 and models.calls == 1
    models.error = None
    now[0] = 31
    assert check()["state"] == "ok" and models.calls == 2
    now[0] = 200
    assert check()["state"] == "ok" and models.calls == 2


# ── Service-wide daily ceilings ───────────────────────────────────────────────

def test_service_daily_request_ceiling_covers_every_phone_and_calls_nothing_after():
    client, fake = service(service_per_day=2)
    assert post(client).status_code == 200 and post(client).status_code == 200
    third = post(client)
    assert third.status_code == 429 and third.json()["error"]["code"] == "service_daily_limit"
    assert 1 <= int(third.headers["Retry-After"]) <= 86400 and len(fake.calls) == 2


def test_daily_budget_stops_readings_once_the_estimate_reaches_it():
    # FakeOpenAI reports 7400 input + 21 output tokens: at $1 / $5 per 1M that is about $0.0075.
    client, fake = service(daily_budget_usd=0.01, price_input_per_m=1.0, price_output_per_m=5.0)
    assert post(client).status_code == 200
    assert post(client).status_code == 200                         # $0.0075 < $0.01: allowed
    third = post(client)
    assert third.status_code == 429 and third.json()["error"]["code"] == "daily_budget"
    assert len(fake.calls) == 2
    status = client.get("/api/v1/status", headers=AUTH).json()
    assert status["limit_reached"] is True and status["ready"] is False


def test_a_refused_ceiling_releases_the_job_for_tomorrow():
    client, fake = service(service_per_day=1)
    assert post(client).status_code == 200
    assert post(client, job_id="0123456789abcdef").json()["error"]["code"] == "service_daily_limit"
    assert len(fake.calls) == 1


def test_billed_failures_are_counted_at_the_worst_case():
    client, fake = service(FakeOpenAI(output_text="not json"), daily_budget_usd=0.0005,
                           price_input_per_m=0.10, price_output_per_m=0.50)
    assert post(client).json()["error"]["code"] == "malformed_model_output"
    assert post(client).json()["error"]["code"] == "daily_budget"
    assert len(fake.calls) == 1


def test_unbilled_failures_are_not_counted_as_spend():
    fake = FakeOpenAI(error=openai.APIConnectionError(request=_request()))
    client, _ = service(fake, daily_budget_usd=0.0001)
    assert post(client).status_code == 503
    assert post(client).status_code == 503                         # still trying: nothing was billed


def test_spend_guard_starts_again_at_utc_midnight():
    now = [86400 * 100 + 3600.0]
    guard = SpendGuard(settings(service_per_day=1), clock=lambda: now[0])
    guard.check()
    with pytest.raises(ApiFailure) as caught:
        guard.check()
    assert caught.value.code == "service_daily_limit"
    now[0] += 86400 - 3600
    guard.check()


def test_budget_zero_switches_the_budget_off():
    guard = SpendGuard(settings(daily_budget_usd=0))
    guard.record(10_000_000, 10_000_000)
    guard.check()


def test_ceiling_settings_are_read_and_validated(monkeypatch):
    monkeypatch.setenv("OCR_SERVICE_PER_DAY", "50")
    monkeypatch.setenv("OCR_DAILY_BUDGET_USD", "0.25")
    s = from_env()
    assert s.service_per_day == 50 and s.daily_budget_usd == 0.25
    assert Settings().service_per_day == 200 and Settings().daily_budget_usd == 1.0
    assert any("OCR_DAILY_BUDGET_USD" in p for p in settings(daily_budget_usd=-1).problems())
    assert any("OCR_SERVICE_PER_DAY" in p for p in settings(service_per_day=0).problems())


# ── Counters that survive restarts (OCR_USAGE_FILE) and total caps ────────────

def test_counters_survive_a_restart_with_a_usage_file(tmp_path):
    usage = str(tmp_path / "vol" / "usage.json")
    client, fake = service(usage_file=usage, total_limit=10)
    assert post(client).status_code == 200 and post(client).status_code == 200
    restarted, _ = service(usage_file=usage, total_limit=10)       # a new process, same volume
    limits = restarted.get("/api/v1/status", headers=AUTH).json()["limits"]
    assert limits["total_used"] == 2 and limits["service_used_today"] == 2 and limits["persistent"] is True
    assert limits["total_spent_usd"] > 0


def test_total_reading_cap_holds_across_restarts_and_days(tmp_path):
    usage = str(tmp_path / "usage.json")
    client, fake = service(usage_file=usage, total_limit=2)
    assert post(client).status_code == 200 and post(client).status_code == 200
    again, fake2 = service(usage_file=usage, total_limit=2)
    refused = post(again)
    assert refused.status_code == 429 and refused.json()["error"]["code"] == "total_limit"
    assert fake2.calls == []
    import json as _json
    state = _json.load(open(usage))
    state["day"] -= 1                                               # yesterday: daily counts reset, total not
    _json.dump(state, open(usage, "w"))
    tomorrow, fake3 = service(usage_file=usage, total_limit=2)
    assert post(tomorrow).json()["error"]["code"] == "total_limit" and fake3.calls == []


def test_total_budget_cap(tmp_path):
    client, fake = service(usage_file=str(tmp_path / "u.json"), total_budget_usd=0.005,
                           price_input_per_m=1.0, price_output_per_m=5.0)
    assert post(client).status_code == 200                          # ~$0.0075 recorded
    assert post(client).json()["error"]["code"] == "total_budget" and len(fake.calls) == 1


def test_an_unreadable_usage_file_refuses_readings(tmp_path):
    usage = tmp_path / "usage.json"
    usage.write_text("{ not json")
    client, fake = service(usage_file=str(usage))
    reply = post(client)
    assert reply.status_code == 503 and reply.json()["error"]["code"] == "usage_store_unavailable"
    assert fake.calls == []
    status = client.get("/api/v1/status", headers=AUTH).json()
    assert status["ready"] is False and status["limits"]["store_ok"] is False


def test_an_unwritable_usage_file_refuses_before_openai(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    client, fake = service(usage_file=str(blocker / "usage.json"))  # its "directory" is a file
    reply = post(client)
    assert reply.status_code == 503 and reply.json()["error"]["code"] == "usage_store_unavailable"
    assert fake.calls == []


def test_usage_file_is_replaced_atomically(tmp_path):
    from basira_cloud_ocr.app import UsageStore
    store = UsageStore(str(tmp_path / "u.json"))
    store.save({"day": 1, "count": 1, "cost": 0.1, "total_count": 1, "total_cost": 0.1})
    assert store.load()["total_count"] == 1
    assert not (tmp_path / "u.json.tmp").exists()


def test_total_settings_are_read(monkeypatch):
    monkeypatch.setenv("OCR_TOTAL_LIMIT", "10")
    monkeypatch.setenv("OCR_TOTAL_BUDGET_USD", "0.10")
    monkeypatch.setenv("OCR_USAGE_FILE", "/data/usage.json")
    s = from_env()
    assert (s.total_limit, s.total_budget_usd, s.usage_file) == (10, 0.10, "/data/usage.json")
    assert any("OCR_TOTAL_LIMIT" in p for p in settings(total_limit=-1).problems())
