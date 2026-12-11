from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import pytest
from azure.core.exceptions import AzureError, ResourceExistsError
import app as clinic

NOW = datetime(2030, 1, 10, 12, 30, tzinfo=clinic.TZ)
GOOD = {"name": "Asha Rao", "day": "2030-01-11", "slot": "09:00"}

@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    monkeypatch.setattr(clinic, "table", None)
    monkeypatch.setattr(clinic, "now", lambda: NOW)
    monkeypatch.delenv("CHAOS_KEY", raising=False)
    monkeypatch.delenv("FAIL_READY", raising=False)
    clinic.local.clear()

def post(**changes):
    return clinic.app.test_client().post("/", data={**GOOD, **changes}).status_code

@pytest.mark.parametrize("second", ["Asha Rao", "Ravi"])
def test_duplicates(second):
    assert post() == 200
    assert post(name=second) == 409

def test_concurrent_bookings():
    with ThreadPoolExecutor(20) as pool:
        codes = list(pool.map(lambda _: post(), range(40)))
    assert codes.count(200) == 1 and codes.count(409) == 39

@pytest.mark.parametrize("bad", [{"name": ""}, {"name": "<b>"}, {"day": "2030-02-30"},
    {"day": "2030-01-09"}, {"day": "2030-01-10", "slot": "12:00"}, {"day": "2031-01-01"}, {"slot": "13:00"}])
def test_invalid(bad):
    assert post(**bad) == 400

class FakeTable:
    def __init__(self, error):
        self.error = error
    def create_entity(self, entity):
        raise self.error
    def query_entities(self, query):
        raise self.error

@pytest.mark.parametrize("error,code", [(ResourceExistsError(), 409), (AzureError("down"), 503)])
def test_storage_errors(monkeypatch, error, code):
    monkeypatch.setattr(clinic, "table", FakeTable(error))
    assert post() == code

def test_health_and_ready(monkeypatch):
    client = clinic.app.test_client()
    assert client.get("/health").status_code == 200
    assert client.get("/ready").status_code == 200
    monkeypatch.setenv("FAIL_READY", "true")
    assert client.get("/ready").status_code == 503

def test_crash_protection(monkeypatch):
    client = clinic.app.test_client()
    assert client.post("/crash").status_code == 404
    monkeypatch.setenv("CHAOS_KEY", "k")
    assert client.post("/crash", headers={"X-Chaos-Key": "no"}).status_code == 404
    assert client.post("/crash", headers={"X-Chaos-Key": "k"}).status_code == 409
