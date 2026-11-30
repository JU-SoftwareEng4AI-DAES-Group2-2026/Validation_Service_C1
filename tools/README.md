# tools/

The sender can also run in Docker. From the repository root,
`docker compose --profile demo up --build` starts the API and the sender together.
See the [Docker guide](../docs/docker.md) for short replays and HTTP verification.

## docker_smoke_test.py

Checks a running API's health, validation and imputation over HTTP. Uses only
Python's standard library. Run `python tools/docker_smoke_test.py --url http://localhost:8000`
or `docker compose exec -T validation-service python tools/docker_smoke_test.py`.

## export_c2_schema.py

Writes the generated C2 contract artefacts: `docs/c2-contract.schema.json` (from the
request model) and the example block between the `c2-examples` markers in
`docs/c2-contract.md`. The examples come from `tools/c2_examples.py`, which the tool
loads by file path and which runs the real ingest-to-builder path. The prose in the
doc is never touched.

```bash
uv run python tools/export_c2_schema.py          # write stale artefacts
uv run python tools/export_c2_schema.py --check  # exit 1 and list stale artefacts
```

Tests run the same check in CI and in the Docker test stage.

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
