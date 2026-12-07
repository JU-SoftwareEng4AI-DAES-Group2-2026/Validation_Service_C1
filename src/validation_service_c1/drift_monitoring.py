"""Source-independent, as-of-window sensor drift monitoring.

Each window is cleaned against its own exclusive end, using all supplied earlier
history for frozen runs and spike neighbours. Later windows cannot change the
fixed or adjacent reference. The existing corruption rules still use neighbours
within a window's available history; this is retrospective monitoring at window
close, not a causal per-reading detector. Labels and other metadata are ignored.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal, get_args

import polars as pl

from validation_service_c1.c2_schema import OperatingMode
from validation_service_c1.corrupted_measurements import TIMESTAMP, detect_corrupted
from validation_service_c1.detect_and_impute import MACHINE, MODE, SENSOR_DATA
from validation_service_c1.drift_detection import MIN_VALID_OBSERVATIONS, DriftResult, detect_drift

INPUT_COLUMNS = [TIMESTAMP, MACHINE, MODE, *SENSOR_DATA]
OPERATING_MODES: tuple[str, ...] = tuple(sorted(get_args(OperatingMode)))
ComparisonType = Literal["fixed", "adjacent"]


def _utc_naive(value: datetime) -> datetime:
    """Treat naive times as UTC and normalize aware times to naive UTC."""
    return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo is not None else value


@dataclass(frozen=True)
class MonitoringConfig:
    """Window bounds and sample guards; timestamps are interpreted as UTC.

    ``expected_interval`` checks coverage at the outer window boundaries. It
    describes source cadence, not scheduling, and does not prove that interior
    readings or every machine are present. All windows are [start, end).
    """

    reference_start: datetime
    reference_end: datetime
    current_end: datetime
    window_length: timedelta = timedelta(days=7)
    min_observations: int = 100
    expected_interval: timedelta = timedelta(hours=1)

    def __post_init__(self) -> None:
        for name in ("reference_start", "reference_end", "current_end"):
            value = getattr(self, name)
            if not isinstance(value, datetime):
                raise TypeError(f"{name} must be a datetime")
            object.__setattr__(self, name, _utc_naive(value))
        if not isinstance(self.window_length, timedelta) or self.window_length <= timedelta(0):
            raise ValueError("window_length must be a positive timedelta")
        if (
            not isinstance(self.expected_interval, timedelta)
            or not timedelta(0) < self.expected_interval <= self.window_length
        ):
            raise ValueError("expected_interval must be positive and no longer than window_length")
        if type(self.min_observations) is not int or self.min_observations < MIN_VALID_OBSERVATIONS:
            raise ValueError(f"min_observations must be an integer >= {MIN_VALID_OBSERVATIONS}")
        if self.reference_start >= self.reference_end:
            raise ValueError("reference_start must be before reference_end")
        try:
            current_start = self.current_end - self.window_length
            self.current_end - 2 * self.window_length
        except OverflowError as exc:
            raise ValueError("window_length extends outside the supported datetime range") from exc
        if self.reference_end > current_start:
            raise ValueError("reference_end must be at or before the current window start")


@dataclass(frozen=True)
class WindowSummary:
    """Sample accounting after corruption exclusion, then invalid-row exclusion.

    Exclusion counts are disjoint. Coverage describes the supplied source's
    outer bounds before cleaning; a mode absent in a window has zero samples.
    """

    start: datetime
    end: datetime
    original_rows: int
    excluded_corrupted_rows: int
    excluded_invalid_rows: int
    valid_rows: int
    coverage_reason: str | None


@dataclass(frozen=True)
class MonitoringComparison:
    """One comparison, including the reusable detector result or a skip reason."""

    comparison_type: ComparisonType
    operating_mode: str | None
    reference: WindowSummary
    current: WindowSummary
    result: DriftResult | None
    skip_reason: str | None

    @property
    def status(self) -> str:
        """Distinguish skipped comparisons from evaluated drift/no-drift."""
        if self.result is None:
            return "skipped"
        return "drift" if self.result.dataset_drift else "no_drift"


@dataclass
class _PreparedWindow:
    start: datetime
    end: datetime
    rows: pl.DataFrame
    coverage_reason: str | None

    def subset(self, mode: str | None) -> tuple[WindowSummary, pl.DataFrame]:
        rows = self.rows if mode is None else self.rows.filter(pl.col(MODE) == mode)
        uncorrupted = rows.filter(~pl.col("_corrupted"))
        valid = uncorrupted.filter(~pl.col("_invalid"))
        return (
            WindowSummary(
                start=self.start,
                end=self.end,
                original_rows=rows.height,
                excluded_corrupted_rows=rows.height - uncorrupted.height,
                excluded_invalid_rows=uncorrupted.height - valid.height,
                valid_rows=valid.height,
                coverage_reason=self.coverage_reason,
            ),
            valid.select(SENSOR_DATA),
        )


def _prepare_window(df: pl.DataFrame, start: datetime, end: datetime, interval: timedelta) -> _PreparedWindow:
    # Cut off before detection, not after: frozen runs and spike neighbours must
    # never see observations at/after this particular window's end.
    history = df.filter(pl.col(TIMESTAMP) < end).sort(MACHINE, TIMESTAMP)
    first, last = history.select(pl.col(TIMESTAMP).min(), pl.col(TIMESTAMP).max().alias("last")).row(0)
    coverage = None
    if first is None or last is None:
        coverage = "no historical observations before window end"
    elif first > start:
        coverage = f"historical coverage starts at {first.isoformat()}, after window start {start.isoformat()}"
    elif end - last > interval:
        coverage = f"historical coverage ends at {last.isoformat()}, earlier than the expected final observation"

    flags = [f"{sensor}_{kind}" for sensor in SENSOR_DATA for kind in ("frozen", "spike")]
    if history.is_empty():
        flagged = history.with_columns(pl.lit(False).alias("_corrupted"))
    else:
        flagged = detect_corrupted(history).with_columns(pl.any_horizontal(flags).alias("_corrupted"))
    rows = flagged.filter(pl.col(TIMESTAMP) >= start).with_columns(
        (~pl.all_horizontal(pl.col(SENSOR_DATA).is_not_null() & pl.col(SENSOR_DATA).is_finite())).alias("_invalid")
    )
    return _PreparedWindow(start, end, rows, coverage)


def monitor_drift(df: pl.DataFrame, config: MonitoringConfig) -> list[MonitoringComparison]:
    """Compare a fixed reference and the previous window with the current one.

    Required columns are ``INPUT_COLUMNS``. Sensors must be numerical, timestamps
    must be Polars Datetime, machine IDs must be nonempty, and modes must use the
    existing canonical spellings. Additional columns never enter preparation or
    detection. Naive timestamps represent UTC; aware timestamps are converted.

    Returns ten comparisons: two reference types, each overall and for all four
    defined modes. Empty, under-sampled or temporally truncated windows produce
    skips with sample counts and reasons, not negative drift decisions. Malformed
    configuration or input schemas raise ValueError/TypeError. Coverage checks outer bounds
    using ``expected_interval``; they do not detect all internal or machine gaps.

    Supply earlier chronological context as well as comparison windows. There is
    no imputation, mode-based cleaning, or use of labels. Frozen/spike rules run
    per machine before mode selection. No observation at/after a window's end
    can influence its cleaning, including the fixed reference's cleaning.
    """
    missing = [column for column in INPUT_COLUMNS if column not in df.columns]
    if missing:
        raise ValueError(f"monitoring input is missing required columns: {missing}")
    timestamp_dtype = df.schema[TIMESTAMP]
    if not isinstance(timestamp_dtype, pl.Datetime):
        raise TypeError("timestamp must have Polars Datetime dtype")
    non_numeric = [sensor for sensor in SENSOR_DATA if not df.schema[sensor].is_numeric()]
    if non_numeric:
        raise ValueError(f"sensor columns must be numerical: {non_numeric}")
    if df[TIMESTAMP].null_count():
        raise ValueError("timestamp must not contain nulls")
    data = df.select(INPUT_COLUMNS)
    if timestamp_dtype.time_zone is not None:
        data = data.with_columns(pl.col(TIMESTAMP).dt.convert_time_zone("UTC").dt.replace_time_zone(None))
    data = data.filter(pl.col(TIMESTAMP) < config.current_end).with_columns(
        pl.col(SENSOR_DATA).cast(pl.Float64), pl.col(MACHINE, MODE).cast(pl.String)
    )
    if data.filter(pl.col(MACHINE).is_null() | (pl.col(MACHINE).str.len_chars() == 0)).height:
        raise ValueError("machine_id must contain nonempty identifiers")
    if data.filter(pl.col(MODE).is_null() | ~pl.col(MODE).is_in(OPERATING_MODES)).height:
        raise ValueError(f"operating_mode must contain only {OPERATING_MODES}")
    if data.select(pl.struct(MACHINE, TIMESTAMP).is_duplicated().any()).item():
        raise ValueError("duplicate machine_id/timestamp observations are ambiguous for chronological cleaning")

    current_start = config.current_end - config.window_length
    current = _prepare_window(data, current_start, config.current_end, config.expected_interval)
    references: dict[ComparisonType, _PreparedWindow] = {
        "fixed": _prepare_window(data, config.reference_start, config.reference_end, config.expected_interval),
        "adjacent": _prepare_window(
            data, current_start - config.window_length, current_start, config.expected_interval
        ),
    }
    comparisons = []
    for comparison_type, reference in references.items():
        for mode in (None, *OPERATING_MODES):
            reference_summary, reference_data = reference.subset(mode)
            current_summary, current_data = current.subset(mode)
            reasons = []
            for name, summary in (("reference", reference_summary), ("current", current_summary)):
                if summary.coverage_reason:
                    reasons.append(f"{name}: {summary.coverage_reason}")
                if summary.valid_rows < config.min_observations:
                    reasons.append(
                        f"{name}: {summary.valid_rows} valid observations; requires {config.min_observations}"
                    )
            skip_reason = "; ".join(reasons) or None
            result = None if skip_reason else detect_drift(reference_data, current_data)
            comparisons.append(
                MonitoringComparison(comparison_type, mode, reference_summary, current_summary, result, skip_reason)
            )
    return comparisons
