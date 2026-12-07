# tools/

The sender can also run in Docker. From the repository root,
`docker compose --profile demo up --build` starts the API and the sender together.
See the [Docker guide](../docs/docker.md) for short replays and HTTP verification.

## docker_smoke_test.py

Checks a running API's health, validation and imputation over HTTP. Uses only
Python's standard library. Run `python tools/docker_smoke_test.py --url http://localhost:8000`
or `docker compose exec -T validation-service python tools/docker_smoke_test.py`.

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

## drift_check.py

Run the database-independent drift monitor from the repository root:

```bash
uv run python -m tools.drift_check --end-date 2014-08-09
uv run python -m tools.drift_check --end-date 2014-08-09 --parquet-path predictive_maintenance_data.parquet --reference-start 2012-01-14 --reference-end 2014-01-14 --window-days 7 --min-observations 100 --expected-interval-hours 1 --output-dir reports/drift_monitoring
```

### Windows, cadence and method

All dates are UTC, with inclusive starts and exclusive ends. Naive source
timestamps represent UTC; timezone-aware timestamps are converted to UTC.
For `--end-date 2014-08-09`, the current window is August 2-9, the previous
adjacent window is July 26-August 2, and the fixed training reference is
January 14, 2012-January 14, 2014. Both reference types are compared with the
current window, overall and independently for HIGH_LOAD, IDLE, NORMAL and OVERLOAD.
The five sensors are temperature, vibration, pressure, rpm and power.

The proposed monitoring frequency is **once per simulated day**, with a trailing
seven-day current window and the preceding seven-day reference window. Scheduling
is **not implemented**: each CLI invocation uses its explicit dataset cutoff,
never the computer's current date. Daily invocations would have overlapping
windows and correlated alerts; these are not independent confirmations.

Evidently 0.7.23's `Report`/`DataDriftPreset` API computes normalized Wasserstein
distance, dividing each sensor's distance by its reference population standard
deviation, with Evidently's 0.001 normalization floor. A sensor drifts at a score
**>= 0.1**; dataset drift requires a drifted share **>= 0.5** (three of five sensors).
These are distance scores, not p-values, probabilities or measures of model accuracy.
The same method and thresholds apply overall and within each mode. Scores depend
on the reference distribution's scale, so compare them with that context.

The minimum is provisionally **100 valid observations on each side**, configurable
with `--min-observations`. It is an execution guard, not a statistical power or
representativeness guarantee. The reusable detector itself has a two-row minimum;
the monitoring workflow applies the stronger guard before calling it.

### Preparation and skipped comparisons

Only timestamps, machine IDs, operating modes and sensor columns are loaded.
Ground-truth labels are neither loaded nor used to select reference or valid rows.
Supply earlier history for cleaning context. Data is ordered by machine and timestamp;
each window is cleaned using only history before its own exclusive end, so later
observations cannot change its reference. Corruption detection precedes mode selection
to preserve same-machine frozen runs and spike neighbours across mode/window starts.
Rows flagged by the existing corruption rules are excluded, then rows with null,
NaN or infinite values in any sensor are excluded as complete rows. There is no
imputation. Some non-finite rows are already removed by the corruption rules, so
the two exclusion counts are disjoint and sum to total excluded rows.

Missing modes, insufficient samples, and truncated temporal coverage are reported
as `skipped`, with reasons and null scores/drift decisions; a skip is not `no_drift`.
Evaluated comparisons have status `drift` or `no_drift`. Coverage checks the outer source bounds
using `--expected-interval-hours` (the dataset is hourly); it does not guarantee
complete internal coverage or coverage for every machine. Set the interval to
match another source's cadence. Invalid configuration or malformed schemas fail
with a CLI error. The fixed reference must end at or before the current window starts.

### Reports and interpretation

Each run gets a unique directory named with its monitoring cutoff. Evaluated
comparisons produce `fixed__overall.html/.json`, `adjacent__overall.html/.json`
and the corresponding `fixed__mode_<mode>` / `adjacent__mode_<mode>` files.
HTML shows Evidently's distributions and scores; JSON contains its metric results.
`summary.json` records the configuration, UTC window bounds, original/valid and
excluded row counts, per-sensor scores/statuses, dataset drift, thresholds, skip
reasons and report paths. Skipped comparisons do not receive Evidently reports.

The default location is `reports/drift_monitoring/end_<cutoff>__<unique-id>/`.
Inspect sample/exclusion counts and continuous scores alongside binary decisions.
Generated reports are ignored by Git; custom output directories should likewise
be kept out of commits. Local files are not database persistence of drift reports.

### Reproducible historical evaluation

With the checked-in Parquet dataset and locked dependencies, run:

```bash
uv run python -m tools.drift_check --end-date 2014-01-21
uv run python -m tools.drift_check --end-date 2014-08-02
uv run python -m tools.drift_check --end-date 2014-08-09
```

These maintained commands reproduce the cleaned fixed-reference and adjacent-window
checks, including every mode, without relying on the temporary `drift_experiment.py`.
The following overall results were observed; scores are rounded here, while report
JSON retains full precision:

| Reference | Current window (2014) | Valid reference/current | Temperature | RPM | Drifted sensors |
|---|---|---:|---:|---:|---:|
| Cleaned training | January 14-21 | 348,749 / 3,344 | 0.5542 | 0.2370 | 4/5 |
| Cleaned January 7-14 | January 14-21 | 3,337 / 3,344 | 0.1269 | 0.0400 | 3/5 |
| Cleaned training | July 26-August 2 | 348,749 / 3,330 | 0.5844 | 0.2283 | 4/5 |
| Cleaned July 19-26 | July 26-August 2 | 3,348 / 3,330 | 0.3689 | 0.0124 | 3/5 |
| Cleaned training | August 2-9 | 348,749 / 3,334 | 1.1007 | 0.9794 | 4/5 |
| Cleaned July 26-August 2 | August 2-9 | 3,330 / 3,334 | 0.5932 | 0.7191 | 4/5 |

The fixed-reference and August adjacent comparisons flagged temperature,
vibration, pressure and RPM; power stayed below 0.1. Earlier adjacent windows
also triggered dataset drift (3/5), with RPM below threshold. Thus adjacent binary
alerts do not uniquely identify August either. The earlier exploratory raw adjacent comparison also
flagged 4/5, but its temperature score was only 0.1051. Corruption exclusion raised
that score to 0.5932 and reduced reference temperature standard deviation from
58.05 to 8.87. The permanent CLI always cleans its input; it has no raw-data bypass.

Within every operating mode, training-versus-January, training-versus-July,
training-versus-August and July-versus-August comparisons flagged 5/5 sensors.
All mode subsets met the 100-row guard. Mode proportions varied modestly, while
within-mode sensor changes remained; proportions alone cannot explain the alerts.
Grouping by mode did not resolve persistent binary baseline alerts. Against the
same training references, within-mode temperature scores rose from about
0.66-0.68 in July to 1.26-1.30 in August, and RPM from 1.15-1.66 to 4.83-7.34.

The August change is detectable, but January and pre-August runtime periods already
trigger the fixed-reference alert. The binary training-baseline alert cannot
uniquely identify the new August shift. Continuous scores and adjacent comparisons
provide additional evidence; neither directly establishes model degradation.

### Handling strategy and limitations

**Data drift** is a change in observed input distributions. **Concept drift** is
a change in the relationship between inputs and the target. Input drift alone
does not prove concept drift, and a model can degrade without marginal input drift.

For an alert:

1. Review the affected sensors, operating modes, reference choice, sample coverage,
   corruption exclusions and missingness. Repair data/pipeline problems and rerun
   monitoring before attributing an alert to a process or model change.
2. Evaluate model behaviour and performance using reviewed or labelled observations
   and suitable time-separated validation. Assess whether the change materially
   affects predictions; drift scores alone are insufficient evidence for retraining.
3. Retrain and validate only when justified. Register and promote the candidate
   through the existing N3 workflow when available; this CLI does not register,
   promote or replace models.

The detector is univariate: it can miss changed dependencies between sensors with
unchanged marginal distributions. It pools machines within each scope, which can
mask individual-machine changes. The provisional sample minimum does not address
temporal dependence or rare modes. Complete-row exclusion can bias distributions
and does not detect missingness drift. Coverage checks can miss internal gaps and
individual-machine outages. Retrospective corruption rules use neighbours available
at window close, so flags near boundaries can differ from full-history experiments
or causal per-reading decisions. Each invocation reloads/recleans history in memory.
The thresholds are uncalibrated for this application; false-alert rates, detection
delays, reference representativeness and performance impact remain to be evaluated.

PostgreSQL integration and end-to-end verification remain pending
[issue #42](https://github.com/JU-SoftwareEng4AI-DAES-Group2-2026/Validation_Service_C1/issues/42).
Scheduling, automatic retraining, C2 drift forwarding and database persistence of
drift reports are not implemented. This standalone N8 workflow does not modify
the existing ingestion, validation, imputation, corruption detection or model training.
