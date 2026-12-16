"""Tests for the M7 step of chunk_service.receive_chunk: the unusual-condition model.

The bundled model is put on app.state directly, so no MLflow server is needed.
"""

import pytest
from fastapi.testclient import TestClient

from validation_service_c1.api import app
from validation_service_c1.c2_schema import DriftChunk
from validation_service_c1.model_registry import load_bundled

pytestmark = pytest.mark.usefixtures("mock_database_persistence")

client = TestClient(app)


def make_record(hour=0, **overrides):
    # Readings vary a little by hour: 3+ identical values in a row count as frozen.
    record = {
        "timestamp": f"2014-01-14T{hour:02d}:00:00",
        "machine_id": "M001",
        "operating_mode": "NORMAL",
        "temperature": 70.0 + hour * 0.1,
        "vibration": 0.3 + hour * 0.01,
        "pressure": 5.0 + hour * 0.01,
        "rpm": 1500.0 + hour,
        "power": 12.0 + hour * 0.1,
    }
    record.update(overrides)
    return record


class FakeForwarder:
    def __init__(self):
        self.submitted: list[DriftChunk] = []

    def submit(self, chunk: DriftChunk) -> None:
        self.submitted.append(chunk)


@pytest.fixture
def forwarder(monkeypatch):
    fake = FakeForwarder()
    # raising=False: these attributes only exist while the lifespan runs.
    monkeypatch.setattr(app.state, "forwarder", fake, raising=False)
    return fake


def test_model_labels_clean_rows_and_nulls_flagged_rows(monkeypatch, forwarder):
    model = load_bundled()
    monkeypatch.setattr(app.state, "model", model, raising=False)
    # The middle reading is missing a temperature, so M2 imputes and flags it.
    records = [make_record(0), make_record(1, temperature=None), make_record(2)]

    response = client.post("/v1/chunks", json={"records": records})

    assert response.status_code == 200
    labels = [r["unusual_operating_condition"] for r in response.json()["records"]]
    assert isinstance(labels[0], bool)
    assert labels[1] is None
    assert isinstance(labels[2], bool)

    (chunk,) = forwarder.submitted
    assert chunk.model_version == f"{model.name}-v{model.version}"
    assert [r.unusual_operating_condition for r in chunk.readings] == labels


def test_without_a_model_c2_is_told_no_model_was_used(monkeypatch, forwarder):
    monkeypatch.setattr(app.state, "model", None, raising=False)

    response = client.post("/v1/chunks", json={"records": [make_record(0)]})

    assert response.status_code == 200
    assert "unusual_operating_condition" not in response.json()["records"][0]
    (chunk,) = forwarder.submitted
    assert chunk.model_version == "no model used"


def test_spikes_frozen_and_missing_readings_are_imputed_and_flagged(monkeypatch, forwarder):
    model = load_bundled()
    monkeypatch.setattr(app.state, "model", model, raising=False)
    temperatures = [70.0, 1070.0, 71.0, None, 69.0, 72.0]
    # Near 5.0, so 5.0 is only the dataset's frozen value and not also a spike.
    vibrations = [4.0, 4.1, 4.2, 4.3, 5.0, 4.4]
    records = [
        make_record(hour, temperature=t, vibration=v)
        for hour, (t, v) in enumerate(zip(temperatures, vibrations, strict=True))
    ]

    response = client.post("/v1/chunks", json={"records": records})

    assert response.status_code == 200
    out = response.json()["records"]
    issues = [[(f["sensor"], f["issue"], f["original_value"]) for f in r["quality_flags"]] for r in out]
    assert issues == [
        [],
        [("temperature", "sensor_spike", 1070.0)],
        [],
        [("temperature", "missing_value", None)],
        [("vibration", "sensor_frozen", 5.0)],
        [],
    ]
    assert out[1]["temperature"] < 100
    assert out[4]["vibration"] != 5.0
    labels = [r["unusual_operating_condition"] for r in out]
    assert [label is None for label in labels] == [False, True, False, True, True, False]

    (chunk,) = forwarder.submitted
    assert [r.unusual_operating_condition for r in chunk.readings] == labels
