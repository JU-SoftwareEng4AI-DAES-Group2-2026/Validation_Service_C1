# tools/

The sender can also run in Docker. From the repository root,
`docker compose --profile demo up --build` starts the API and the sender together.
See the [Docker guide](../docs/docker.md) for short replays and HTTP verification.

## docker_smoke_test.py

Checks a running API's health, validation and imputation over HTTP. Uses only
Python's standard library. Run `python tools/docker_smoke_test.py --url http://localhost:8000`
or `docker compose exec -T validation-service python tools/docker_smoke_test.py`.

## export_c2_contract.py

Writes or checks the generated example block in `docs/c2-contract.md`, between the
`c2-examples` markers. The examples come from `tools/c2_examples.py`, which the tool
loads by file path and which runs the real ingest-to-builder path. The prose in the
doc is never touched.

```bash
uv run python tools/export_c2_contract.py          # write a stale example block
uv run python tools/export_c2_contract.py --check  # exit 1 and list stale artefacts
```

Tests run the same check in CI and in the Docker test stage.

## Generated C2 client models

`docs/c2-openapi.yaml` is the source of C1's models for the C2 request. Run
`uv run datamodel-codegen` to write `src/validation_service_c1/c2_client/models.py`,
and `uv run python -m datamodel_code_generator --check` to verify that the committed
file is current. Never edit `models.py` by hand.

After any change to the spec, or a bump of datamodel-code-generator or ruff in
`uv.lock`, regenerate the models and commit them. The staleness test in
`test/validation_service_c1/c2_openapi_spec_test.py` runs in CI and in the Docker
test stage, so a stale file fails the build.

## capture_golden_responses.py

One-off capture of the pre-refactor `POST /v1/chunks` responses into
`test/validation_service_c1/golden/chunk_responses.json`. It refuses to overwrite an
existing fixture without `--force`, so a later refactor cannot silently absorb a
changed response.

## chunk_sender.py

Replays year 3 of `predictive_maintenance_data.parquet` to `POST http://localhost:3333/v1/chunks`,
one chunk per machine per day (20 machines per day), with one day every 5 seconds.
The same options always send the same chunks in the same order.

```bash
python tools/chunk_sender.py                     # all of year 3
python tools/chunk_sender.py --interval 1        # one day per second
python tools/chunk_sender.py --days 3            # only the first 3 days
python tools/chunk_sender.py --dry-run --days 1  # print the JSON, send nothing
python tools/chunk_sender.py --url http://localhost:8000/v1/chunks # Change the url from its preset
python tools/chunk_sender.py --chunk-hours 6     # 6 hourly readings per chunk instead of 24
python tools/chunk_sender.py --machines M001 M002 --start 2014-03-01 --end 2014-03-31  # end is inclusive
```

By default each chunk has one machine's 24 hourly readings for one day:

```json
{
  "records": [
    {
      "timestamp": "2014-01-14T00:00:00",
      "machine_id": "M001",
      "operating_mode": "NORMAL",
      "temperature": 62.30627272064564,
      "vibration": 7.289666888263661,
      "pressure": 93.29908467406555,
      "rpm": 1621.8620237298148,
      "power": 236.9834106040295
    }
  ]
}
```

`operating_mode` is one of `NORMAL`, `HIGH_LOAD`, `IDLE` or `OVERLOAD`.
`temperature` can be `null`.
