"""Fixture and renderer for the examples in docs/c2-contract.md.

The examples come from the production path (``SensorBatch`` ->
``service.process_chunk`` -> ``build_c2_requests``), so the doc cannot drift from
the builder. This is a support script for the contract export tool in tools/ and
the tests; it is not part of the service and is loaded by file path.
"""

import json

from validation_service_c1 import service
from validation_service_c1.c2_client.models import MachineDataRequest
from validation_service_c1.c2_contract import build_c2_requests
from validation_service_c1.schema import SensorBatch

# Ingest records for one chunk. Temperature is missing from every M001 reading
# and imputation never borrows from another machine, so M002's temperature does
# not fill it: M001 is sent with a machine-level null (a left_missing quality
# flag on every reading). M001's missing rpm is imputed as the median of 1500.0
# and 1501.0 (1500.5) and gets an imputed quality flag. The three M001 timestamp
# spellings (naive, Z, +02:00) all end up as UTC with a Z suffix. M002 is clean
# (quality_flags [], unusual_operating_condition false) and shows OVERLOAD sent
# unchanged.
EXAMPLE_RECORDS: list[dict] = [
    {
        "timestamp": "2014-01-14T10:00:00",
        "machine_id": "M001",
        "operating_mode": "NORMAL",
        "temperature": None,
        "vibration": 2.1,
        "pressure": 98.5,
        "rpm": 1500.0,
        "power": 230.0,
    },
    {
        "timestamp": "2014-01-14T11:00:00Z",
        "machine_id": "M001",
        "operating_mode": "NORMAL",
        "temperature": None,
        "vibration": 2.2,
        "pressure": 98.7,
        "rpm": 1501.0,
        "power": 231.5,
    },
    {
        "timestamp": "2014-01-14T14:00:00+02:00",
        "machine_id": "M001",
        "operating_mode": "NORMAL",
        "temperature": None,
        "vibration": 2.3,
        "pressure": 98.9,
        "rpm": None,
        "power": 232.0,
    },
    {
        "timestamp": "2014-01-14T10:00:00",
        "machine_id": "M002",
        "operating_mode": "OVERLOAD",
        "temperature": 71.4,
        "vibration": 5.8,
        "pressure": 101.2,
        "rpm": 1890.0,
        "power": 310.5,
    },
]


def example_requests() -> list[MachineDataRequest]:
    """Run the fixture through the real ingest-to-builder path.

    Returns:
        One request per machine, in builder order (ascending machine_id).
    """
    batch = SensorBatch.model_validate({"records": EXAMPLE_RECORDS})
    imputed = service.process_chunk(batch).imputed
    return build_c2_requests(imputed)


def render_examples_block() -> str:
    """Render the examples as Markdown for the generated block in the doc.

    Returns:
        Text that starts and ends with a newline (so the surrounding markers stay
        on their own lines) and has no trailing whitespace.
    """
    parts = []
    for number, request in enumerate(example_requests(), start=1):
        body = json.dumps(request.model_dump(mode="json"), indent=2, ensure_ascii=False)
        parts.append(
            f"**Example {number}: {request.machine_id}**\n"
            "\n"
            "```http\n"
            "POST {C2_URL}/api/v1/data\n"
            "Content-Type: application/json\n"
            f"X-Chunk-Id: {request.chunk_id}\n"
            "```\n"
            "\n"
            f"```json\n{body}\n```\n"
        )
    return "\n" + "\n".join(parts)
