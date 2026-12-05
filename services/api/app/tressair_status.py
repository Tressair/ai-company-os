"""Project the status fields of a locally supplied Tressair dashboard snapshot."""

from codecs import BOM_UTF8
from pathlib import Path

from pydantic import AwareDatetime, BaseModel, Field, StrictBool, ValidationError

MAX_SNAPSHOT_BYTES = 2 * 1024 * 1024


class JobStatus(BaseModel):
    id: str = Field(min_length=1)
    job: str = Field(min_length=1)
    chief: str | None = None
    workflow_id: str | None = None
    enabled: StrictBool
    last_run: AwareDatetime | None = None
    late: StrictBool = False


class ControlStatus(BaseModel):
    paused: StrictBool


class DashboardSnapshot(BaseModel):
    generated_at: AwareDatetime
    sample: StrictBool = False
    control: ControlStatus
    jobs: list[JobStatus]


def read_snapshot(path: Path | None) -> dict:
    if path is None:
        return {"status": "unconfigured"}

    try:
        with path.open("rb") as stream:
            data = stream.read(MAX_SNAPSHOT_BYTES + 1)
        if len(data) > MAX_SNAPSHOT_BYTES:
            return {"status": "unavailable"}
        snapshot = DashboardSnapshot.model_validate_json(data.removeprefix(BOM_UTF8))
    except (OSError, ValidationError):
        return {"status": "unavailable"}

    return {
        "status": "available",
        "generated_at": snapshot.generated_at,
        "sample": snapshot.sample,
        "paused": snapshot.control.paused,
        "jobs": snapshot.jobs,
    }
