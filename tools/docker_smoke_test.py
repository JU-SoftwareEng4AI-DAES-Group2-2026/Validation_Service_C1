"""Check the deployed C1 API over HTTP using only the Python standard library.

Run inside the API container:
    docker compose exec -T validation-service python tools/docker_smoke_test.py
Or against a published port:
    python tools/docker_smoke_test.py --url http://localhost:8000
"""

import argparse
import json
import urllib.error
import urllib.request


def request(base_url: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        base_url.rstrip("/") + path,
        data=data,
        headers={"Content-Type": "application/json"},
    )
    try:
        response = urllib.request.urlopen(req, timeout=10)
    except urllib.error.HTTPError as exc:
        response = exc
    with response:
        return response.code, json.load(response)


def check(base_url: str) -> None:
    code, body = request(base_url, "/health")
    assert code == 200 and body == {"status": "ok"}, (code, body)

    record = {
        "timestamp": "2014-01-14T00:00:00",
        "machine_id": "M001",
        "operating_mode": "NORMAL",
        "temperature": 70.0,
        "vibration": 0.3,
        "pressure": 5.0,
        "rpm": 1500.0,
        "power": 12.0,
    }
    missing = {**record, "timestamp": "2014-01-14T01:00:00", "temperature": None}
    # A different machine must not affect M001's median.
    other = {**record, "machine_id": "M002", "temperature": 200.0}
    code, body = request(base_url, "/v1/chunks", {"records": [record, missing, other]})
    assert code == 200 and body["status"] == "success", (code, body)
    assert body["accepted"] == 3 and body["machines"] == ["M001", "M002"], body
    assert body["imputed_per_sensor"]["temperature"] == 1, body
    imputed = next(
        row
        for row in body["records"]
        if row["machine_id"] == "M001" and row["temperature_imputed"]
    )
    assert imputed["temperature"] == 70.0, body
    assert body["still_null"]["temperature"] == 0, body

    invalid = {**record, "operating_mode": "banana"}
    code, body = request(base_url, "/v1/chunks", {"records": [invalid]})
    assert code == 422 and body["status"] == "rejected", (code, body)
    assert body["errors"][0]["field"] == "operating_mode", body
    code, body = request(base_url, "/v1/chunks", {"records": []})
    assert code == 422 and body["status"] == "rejected", (code, body)
    print(
        "PASS: health, multiple machines, missing-value imputation and invalid-input rejection"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    check(parser.parse_args().url)
