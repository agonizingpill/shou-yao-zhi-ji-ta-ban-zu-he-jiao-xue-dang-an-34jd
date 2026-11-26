from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]


class PredictLesson(BaseModel):
    model_config = ConfigDict(extra="forbid")
    loom: Name
    lesson: Name


class RecordPredictions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    loom: Name
    lesson: Name
    token: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]


class ClaimSegment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    loom: Name
    lesson: Name
    segment: Name


class SubmitCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    claim: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
