"""Hand-written base classes for the generated C2 request models.

datamodel-codegen derives the field types from docs/c2-openapi.yaml; the classes
here hold what a generated type cannot say. The generator makes each generated
class inherit from one of them (``base-class`` and ``base-class-map`` in
pyproject.toml), so the rules run on every construction, including nested ones.
"""

from pydantic import BaseModel, ConfigDict


class StrictModel(BaseModel):
    """Config shared by every request model."""

    # strict stops lax coercion such as "1500" -> 1500.0; allow_inf_nan stops
    # NaN being serialised as null (which C2 would read as a missing value);
    # frozen stops chunk_id going stale while a request waits in a queue. The
    # generated subclass adds extra="forbid"; Pydantic merges the two configs.
    model_config = ConfigDict(strict=True, allow_inf_nan=False, frozen=True)


class QualityFlagBase(StrictModel):
    """Base of QualityFlag; cross-field rules are added in the next task."""


class ReadingBase(StrictModel):
    """Base of Reading; cross-field rules are added in the next task."""


class DataDriftBase(StrictModel):
    """Base of DataDrift; cross-field rules are added in the next task."""


class RequestBase(StrictModel):
    """Base of MachineDataRequest; cross-field rules are added in the next task."""
