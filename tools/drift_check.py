"""Run fixed-reference and adjacent-window drift checks from a local Parquet.

    uv run python -m tools.drift_check --end-date 2014-08-09

Times are UTC, all intervals are [start, end), and end-date is an explicit data
cutoff, never the computer's current date. Reports are written to a unique run
directory under reports/drift_monitoring by default.
"""

import argparse
import json
import tempfile
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path

import polars as pl

from validation_service_c1.detect_and_impute import DATA_PATH, SENSOR_DATA
from validation_service_c1.drift_detection import DATASET_DRIFT_THRESHOLD, DRIFT_METHOD, SENSOR_DRIFT_THRESHOLD
from validation_service_c1.drift_monitoring import (
    INPUT_COLUMNS,
    MonitoringComparison,
    MonitoringConfig,
    monitor_drift,
)

DEFAULT_REPORT_DIR = DATA_PATH.parent / "reports" / "drift_monitoring"


def write_reports(comparisons: list[MonitoringComparison], config: MonitoringConfig, output_dir: Path) -> Path:
    """Export evaluated snapshots and a JSON summary without overwriting runs."""
    output_dir.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix=f"end_{config.current_end:%Y%m%dT%H%M%S%f}__", dir=output_dir))
    rows = []
    for comparison in comparisons:
        scope = "overall" if comparison.operating_mode is None else f"mode_{comparison.operating_mode.lower()}"
        stem = f"{comparison.comparison_type}__{scope}"
        result = comparison.result
        reports = None
        if result is not None:
            result.report.save_html(str(run_dir / f"{stem}.html"))
            result.report.save_json(str(run_dir / f"{stem}.json"))
            reports = {"html": f"{stem}.html", "json": f"{stem}.json"}
        rows.append(
            {
                "comparison_type": comparison.comparison_type,
                "operating_mode": comparison.operating_mode,
                "reference": {
                    **asdict(comparison.reference),
                    "excluded_rows": comparison.reference.original_rows - comparison.reference.valid_rows,
                },
                "current": {
                    **asdict(comparison.current),
                    "excluded_rows": comparison.current.original_rows - comparison.current.valid_rows,
                },
                "status": comparison.status,
                "skip_reason": comparison.skip_reason,
                "sensors": {
                    sensor: asdict(result.sensors[sensor])
                    if result
                    else {
                        "drift_score": None,
                        "method": DRIFT_METHOD,
                        "threshold": SENSOR_DRIFT_THRESHOLD,
                        "drift_detected": None,
                    }
                    for sensor in SENSOR_DATA
                },
                "number_of_drifted_sensors": result.number_of_drifted_sensors if result else None,
                "share_of_drifted_sensors": result.share_of_drifted_sensors if result else None,
                "dataset_drift": result.dataset_drift if result else None,
                "dataset_drift_threshold": DATASET_DRIFT_THRESHOLD,
                "reports": reports,
            }
        )
    payload = {
        "schema_version": "1.0",
        "config": {
            "reference_start": config.reference_start.isoformat(),
            "reference_end": config.reference_end.isoformat(),
            "current_end": config.current_end.isoformat(),
            "window_seconds": config.window_length.total_seconds(),
            "expected_interval_seconds": config.expected_interval.total_seconds(),
            "min_observations": config.min_observations,
            "timezone": "UTC",
            "method": DRIFT_METHOD,
            "sensor_threshold": SENSOR_DRIFT_THRESHOLD,
            "dataset_share_threshold": DATASET_DRIFT_THRESHOLD,
        },
        "comparisons": rows,
    }
    # Only WindowSummary start/end values still need datetime serialization.
    (run_dir / "summary.json").write_text(
        json.dumps(payload, default=lambda value: value.isoformat(), allow_nan=False, indent=2) + "\n", encoding="utf-8"
    )
    return run_dir


def main(argv: list[str] | None = None) -> None:
    """Load only required columns, run monitoring, export and print results."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--end-date", type=datetime.fromisoformat, required=True, help="exclusive current-window end (ISO UTC)"
    )
    parser.add_argument("--parquet-path", type=Path, default=DATA_PATH, help="source Parquet path")
    parser.add_argument("--reference-start", type=datetime.fromisoformat, default=datetime(2012, 1, 14))
    parser.add_argument("--reference-end", type=datetime.fromisoformat, default=datetime(2014, 1, 14))
    parser.add_argument("--window-days", type=float, default=7, help="window length in days (default 7)")
    parser.add_argument("--min-observations", type=int, default=100, help="minimum valid rows per subset (default 100)")
    parser.add_argument(
        "--expected-interval-hours", type=float, default=1, help="source cadence for coverage checks (default 1)"
    )
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_REPORT_DIR, help="report directory")
    args = parser.parse_args(argv)
    try:
        config = MonitoringConfig(
            reference_start=args.reference_start,
            reference_end=args.reference_end,
            current_end=args.end_date,
            window_length=timedelta(days=args.window_days),
            min_observations=args.min_observations,
            expected_interval=timedelta(hours=args.expected_interval_hours),
        )
        data = pl.read_parquet(args.parquet_path, columns=INPUT_COLUMNS)
        comparisons = monitor_drift(data, config)
        run_dir = write_reports(comparisons, config, args.output_dir)
    except (TypeError, ValueError, OverflowError, OSError, pl.exceptions.PolarsError) as exc:
        parser.error(str(exc))

    print(f"Monitoring cutoff: {config.current_end.isoformat()} UTC (exclusive)")
    print(f"{'Comparison':11s} {'Mode':10s} {'Valid ref':>9s} {'Valid cur':>9s} {'Drifted':>7s} {'Status':>9s}")
    for comparison in comparisons:
        count = (
            "--" if comparison.result is None else f"{comparison.result.number_of_drifted_sensors}/{len(SENSOR_DATA)}"
        )
        print(
            f"{comparison.comparison_type:11s} {comparison.operating_mode or 'overall':10s} "
            f"{comparison.reference.valid_rows:9,d} {comparison.current.valid_rows:9,d} {count:>7s} {comparison.status:>9s}"
        )
        if comparison.skip_reason:
            print(f"  {comparison.skip_reason}")
    print(f"Reports and summary: {run_dir}")


if __name__ == "__main__":
    main()
