"""Tests for the forwarder's environment configuration (CONF-01, CONF-02).

The tests pass plain dicts as the environment, so they need no monkeypatch and
share no global state, except the one test that checks the ``os.environ`` path.
"""

import dataclasses
import logging
import threading
from pathlib import Path
from typing import Any

import httpx2
import pytest

from validation_service_c1.c2_forwarder import (
    ENV_MAXIMA,
    ENV_VARS,
    C2Forwarder,
    ForwarderConfig,
    build_forwarder_from_env,
    config_from_env,
)

URL = "http://c2.test/api/v1/data"
README = (
    Path(__file__).resolve().parents[2] / "src" / "validation_service_c1" / "README.md"
)

# env var -> (config field, default, valid non-default value as text and as parsed,
# rule). The rule is "int" (>= 1), "positive" (> 0) or "non_negative" (>= 0).
KNOBS = {
    "C2_CONNECT_TIMEOUT_S": ("connect_timeout_s", 3.0, "1.5", 1.5, "positive"),
    "C2_READ_TIMEOUT_S": ("read_timeout_s", 10.0, "2.5", 2.5, "positive"),
    "C2_WRITE_TIMEOUT_S": ("write_timeout_s", 5.0, "3.5", 3.5, "positive"),
    "C2_POOL_TIMEOUT_S": ("pool_timeout_s", 5.0, "4.5", 4.5, "positive"),
    "C2_MAX_ATTEMPTS": ("max_attempts", 10, "7", 7, "int"),
    "C2_MAX_TOTAL_S": ("max_total_s", 120.0, "99.5", 99.5, "positive"),
    "C2_BACKOFF_BASE_S": ("backoff_base_s", 1.0, "2", 2.0, "positive"),
    "C2_BACKOFF_CAP_S": ("backoff_cap_s", 30.0, "40", 40.0, "positive"),
    "C2_QUEUE_SIZE": ("queue_size", 1000, "50", 50, "int"),
    "C2_WORKERS": ("workers", 4, "2", 2, "int"),
    "C2_STATS_INTERVAL_S": ("stats_interval_s", 60.0, "15", 15.0, "positive"),
    "C2_SHUTDOWN_DRAIN_S": ("shutdown_drain_s", 0.0, "2.5", 2.5, "non_negative"),
}


def config_records(caplog: pytest.LogCaptureFixture) -> list[Any]:
    """Return the records the forwarder logged.

    Typed Any because fields such as env_var are set through logging's ``extra``.
    """
    return [record for record in caplog.records if record.name == "uvicorn.error"]


def parse(environ: dict[str, str]) -> ForwarderConfig:
    """Parse an environment that has a valid C2_URL and return the config."""
    config = config_from_env({"C2_URL": "http://c2.test", **environ})
    assert config is not None
    return config


@pytest.mark.parametrize("environ", [{}, {"C2_URL": ""}, {"C2_URL": "   "}])
def test_unset_or_blank_c2_url_disables_forwarding_with_one_log_line(caplog, environ):
    """CONF-01: no C2_URL means no forwarder and exactly one INFO line."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")

    assert config_from_env(environ) is None

    (record,) = config_records(caplog)
    assert record.levelno == logging.INFO
    assert record.getMessage() == "C2 forwarding disabled: C2_URL is not set"


@pytest.mark.parametrize(
    "value",
    [
        "c2.test/api",
        "ftp://c2.test",
        "http:///x",
        "http://c2.test?token=abc",
        "http://c2.test#frag",
        "http://c2.test:abc",
        "http://c2\x00.test",
    ],
)
def test_invalid_c2_url_disables_forwarding_with_one_error_and_no_echo(caplog, value):
    """CONF-01, T-02-03, T-02-04: a bad URL disables forwarding; the value is not logged."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")

    assert config_from_env({"C2_URL": value}) is None

    (record,) = config_records(caplog)
    assert record.levelno == logging.ERROR
    message = record.getMessage()
    assert message.startswith("C2 forwarding disabled: C2_URL is not a valid")
    assert value not in message
    assert "c2.test" not in message
    assert "token" not in message


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("http://c2.test/", URL),
        ("http://c2.test", URL),
        (
            " https://c2.example:8443/prefix/ ",
            "https://c2.example:8443/prefix/api/v1/data",
        ),
        ("HTTP://c2.test", "HTTP://c2.test/api/v1/data"),
    ],
)
def test_c2_url_is_normalised_to_the_data_endpoint(value, expected):
    """CONF-01, DELV-02: whitespace and trailing slashes go; the path is appended."""
    config = config_from_env({"C2_URL": value})

    assert config is not None
    assert config.url == expected


def test_credentials_in_c2_url_are_never_logged(caplog):
    """CONF-01, T-02-04: userinfo in C2_URL never reaches a log message."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")

    async def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200)

    forwarder = build_forwarder_from_env(
        {"C2_URL": "https://user:s3cret@c2.example"},
        transport=httpx2.MockTransport(handler),
    )
    assert forwarder is not None
    forwarder.start()
    forwarder.stop()

    messages = [record.getMessage() for record in config_records(caplog)]
    assert any("C2 forwarder started" in message for message in messages)
    assert not any("s3cret" in message for message in messages)
    assert not any("user" in message for message in messages)


def test_defaults_apply_when_no_knob_is_set(caplog):
    """CONF-02: every knob has its documented default and nothing is logged."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")

    config = parse({})

    assert config == ForwarderConfig(url=URL)
    assert (
        config.connect_timeout_s,
        config.read_timeout_s,
        config.write_timeout_s,
        config.pool_timeout_s,
        config.max_attempts,
        config.max_total_s,
        config.backoff_base_s,
        config.backoff_cap_s,
        config.queue_size,
        config.workers,
        config.stats_interval_s,
        config.shutdown_drain_s,
    ) == (3.0, 10.0, 5.0, 5.0, 10, 120.0, 1.0, 30.0, 1000, 4, 60.0, 0.0)
    assert config_records(caplog) == []


def test_each_knob_is_read_from_its_env_var(caplog):
    """CONF-02: each of the twelve knobs reaches its own field."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")

    for name, (field, _default, text, parsed, _rule) in KNOBS.items():
        config = parse({name: text})
        assert getattr(config, field) == parsed, name
        assert type(getattr(config, field)) is type(parsed), name

    everything = {name: text for name, (_f, _d, text, _p, _r) in KNOBS.items()}
    config = parse(everything)
    for name, (field, _default, _text, parsed, _rule) in KNOBS.items():
        assert getattr(config, field) == parsed, name
    assert config_records(caplog) == []


INVALID_VALUES = [
    ("C2_WORKERS", "abc"),
    ("C2_WORKERS", "2.5"),
    ("C2_WORKERS", "1e3"),
    ("C2_WORKERS", "0"),
    ("C2_WORKERS", "-1"),
    ("C2_MAX_ATTEMPTS", "0"),
    ("C2_QUEUE_SIZE", "0"),
    ("C2_MAX_TOTAL_S", "nan"),
    ("C2_MAX_TOTAL_S", "inf"),
    ("C2_MAX_TOTAL_S", "-inf"),
    ("C2_MAX_TOTAL_S", "0"),
    ("C2_CONNECT_TIMEOUT_S", "0"),
    ("C2_READ_TIMEOUT_S", "-1"),
    ("C2_WRITE_TIMEOUT_S", "fast"),
    ("C2_POOL_TIMEOUT_S", "0"),
    ("C2_BACKOFF_BASE_S", "0"),
    ("C2_STATS_INTERVAL_S", "0"),
    ("C2_SHUTDOWN_DRAIN_S", "-0.001"),
    ("C2_SHUTDOWN_DRAIN_S", "nan"),
]


@pytest.mark.parametrize(("name", "value"), INVALID_VALUES)
def test_invalid_knob_values_fall_back_to_the_default_with_one_warning(
    caplog, name, value
):
    """CONF-02: a bad value is replaced by its default; one WARNING names all three."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    field, default, *_ = KNOBS[name]

    config = parse({name: value})

    assert getattr(config, field) == default
    assert config == ForwarderConfig(url=URL)
    (record,) = config_records(caplog)
    assert record.levelno == logging.WARNING
    assert record.env_var == name
    message = record.getMessage()
    assert name in message
    assert repr(value) in message
    assert str(default) in message


def test_knob_lower_bounds_are_exact(caplog):
    """CONF-02: 1 is the smallest count, 0.001 the smallest time, 0 the smallest drain."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    for name, (field, _default, _text, _parsed, rule) in KNOBS.items():
        if rule == "int":
            assert getattr(parse({name: "1"}), field) == 1, name
        elif rule == "positive":
            environ = {name: "0.001"}
            if name == "C2_BACKOFF_CAP_S":
                # A cap below the (default 1 s) base would be raised to it.
                environ["C2_BACKOFF_BASE_S"] = "0.001"
            assert getattr(parse(environ), field) == 0.001, name
        else:
            assert getattr(parse({name: "0"}), field) == 0.0, name
    config = parse({"C2_BACKOFF_BASE_S": "5", "C2_BACKOFF_CAP_S": "5"})
    assert (config.backoff_base_s, config.backoff_cap_s) == (5.0, 5.0)
    assert config_records(caplog) == []


def test_every_numeric_knob_has_a_maximum():
    """WR-05: each knob has an upper limit, and no limit is below its default."""
    assert set(ENV_MAXIMA) == set(KNOBS)
    for name, (_field, default, _text, _parsed, _rule) in KNOBS.items():
        assert ENV_MAXIMA[name] >= default, name


def test_knob_upper_bounds_are_exact(caplog):
    """WR-05: the maximum is accepted; anything above falls back with one WARNING."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    for name, (field, default, _text, _parsed, rule) in KNOBS.items():
        maximum = ENV_MAXIMA[name]
        at_max = str(int(maximum)) if rule == "int" else repr(maximum)
        above = str(int(maximum) + 1) if rule == "int" else repr(maximum * 1.0001)
        # A cap above the (default) base is fine; a base at its maximum needs a cap.
        extra = {"C2_BACKOFF_CAP_S": at_max} if name == "C2_BACKOFF_BASE_S" else {}

        assert getattr(parse({name: at_max, **extra}), field) == maximum, name
        assert config_records(caplog) == [], name

        assert getattr(parse({name: above}), field) == default, name
        (record,) = config_records(caplog)
        assert record.levelno == logging.WARNING
        assert record.env_var == name
        assert repr(above) in record.getMessage()
        caplog.clear()


def test_backoff_cap_below_base_is_raised_to_the_base(caplog):
    """CONF-02: a cap below the base is raised to the base with one WARNING."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")

    config = parse({"C2_BACKOFF_BASE_S": "5", "C2_BACKOFF_CAP_S": "4"})

    assert (config.backoff_base_s, config.backoff_cap_s) == (5.0, 5.0)
    (record,) = config_records(caplog)
    assert record.levelno == logging.WARNING
    assert record.env_var == "C2_BACKOFF_CAP_S"

    caplog.clear()
    config = parse({"C2_BACKOFF_BASE_S": "40"})
    assert config.backoff_cap_s == 40.0
    assert len(config_records(caplog)) == 1


@pytest.mark.parametrize("blank", ["", "  "])
def test_blank_knob_value_is_treated_as_unset(caplog, blank):
    """CONF-02: an empty knob uses the default without a warning."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")

    config = parse({name: blank for name in KNOBS})

    assert config == ForwarderConfig(url=URL)
    assert config_records(caplog) == []


def test_config_parsing_is_idempotent_and_does_not_mutate_the_mapping(caplog):
    """CONF-02: the same mapping gives equal configs, equal warnings, no changes."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    environ = {
        "C2_URL": "http://c2.test",
        "C2_WORKERS": "abc",
        "C2_MAX_ATTEMPTS": "3",
        "C2_BACKOFF_BASE_S": "5",
        "C2_BACKOFF_CAP_S": "4",
    }
    before = dict(environ)

    first = config_from_env(environ)
    first_messages = [record.getMessage() for record in config_records(caplog)]
    caplog.clear()
    second = config_from_env(environ)
    second_messages = [record.getMessage() for record in config_records(caplog)]

    assert first == second
    assert first is not None
    assert first.workers == 4
    assert first.max_attempts == 3
    assert len(first_messages) == 2
    assert first_messages == second_messages
    assert environ == before


def test_config_is_frozen_and_independent_of_later_env_changes():
    """CONF-02: a built config cannot change, and neither does a built forwarder."""
    environ = {"C2_URL": "http://c2.test", "C2_WORKERS": "2"}
    forwarder = build_forwarder_from_env(environ)
    assert forwarder is not None
    config = forwarder.config

    with pytest.raises(dataclasses.FrozenInstanceError):
        config.workers = 9  # ty: ignore[invalid-assignment]

    environ["C2_WORKERS"] = "9"
    environ["C2_URL"] = "http://other.test"
    assert forwarder.config.workers == 2
    assert forwarder.config.url == URL
    assert config_from_env(environ) != config


def test_two_mappings_give_independent_results(caplog):
    """CONF-01: two calls with different mappings do not share results or log lines."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")

    first = config_from_env({"C2_URL": "http://one.test"})
    second = config_from_env({"C2_URL": "http://two.test"})
    assert first is not None
    assert second is not None
    assert first.url == "http://one.test/api/v1/data"
    assert second.url == "http://two.test/api/v1/data"

    assert config_from_env({}) is None
    assert config_from_env({}) is None
    assert len(config_records(caplog)) == 2


def test_build_forwarder_from_env_returns_none_or_an_unstarted_forwarder():
    """CONF-01: disabled gives None; enabled gives a forwarder that is not started."""
    assert build_forwarder_from_env({}) is None

    forwarder = build_forwarder_from_env({"C2_URL": "http://c2.test"})

    assert isinstance(forwarder, C2Forwarder)
    assert forwarder.counters()["submitted"] == 0
    assert not [t for t in threading.enumerate() if t.name == "c2-forwarder"]


def test_os_environ_is_read_at_call_time_only_when_no_mapping_is_passed(monkeypatch):
    """CONF-01: os.environ is the default source, read when the function is called."""
    monkeypatch.delenv("C2_URL", raising=False)
    assert build_forwarder_from_env() is None

    monkeypatch.setenv("C2_URL", "http://env.test/")
    forwarder = build_forwarder_from_env()

    assert forwarder is not None
    assert forwarder.config.url == "http://env.test/api/v1/data"
    assert build_forwarder_from_env({}) is None


def test_readme_documents_every_forwarder_env_var():
    """CONF-02: operators find every variable in the package README."""
    text = README.read_text(encoding="utf-8")

    assert "## c2_forwarder.py" in text
    assert [name for name in ENV_VARS if name not in text] == []
    assert set(ENV_VARS) == {"C2_URL", *KNOBS}


def test_readme_documents_that_a_shutdown_drop_after_a_send_has_an_unknown_outcome():
    """WR-06: operators are told what attempts>=1 means and that C2 must de-duplicate."""
    text = " ".join(README.read_text(encoding="utf-8").split())

    assert "reason=shutdown" in text
    assert "`attempts=0` means the payload was never sent" in text
    assert "**outcome is unknown**" in text
    assert "`X-Chunk-Id`" in text
    assert "de-duplicate" in text
