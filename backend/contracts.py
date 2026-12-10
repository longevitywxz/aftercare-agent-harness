from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Strict):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=200)


class CreateTicket(Strict):
    title: str = Field(min_length=3, max_length=120)
    description: str = Field(min_length=3, max_length=4000)
    deviceModel: str = Field(default="", max_length=100)
    softwareVersion: str = Field(default="", max_length=60)
    deviceFamily: Literal["learning", "printer"] = "learning"
    connectionType: Literal["", "wifi", "ethernet", "usb"] = ""
    clientPlatform: Literal["", "windows", "mac", "mobile", "other"] = ""
    errorCode: str = Field(default="", max_length=40)
    requestId: str = Field(min_length=1, max_length=80)


class Mutation(Strict):
    expectedVersion: int = Field(ge=1)
    requestId: str = Field(min_length=1, max_length=80)


class Retry(Mutation):
    acknowledgeNewProviderRequest: bool = False


class CheckUpdate(Mutation):
    checks: dict[Literal['tray_size', 'actual_paper', 'job_size'], Literal['confirmed', 'pending']] = Field(min_length=1, max_length=3)


class Supplement(Mutation):
    content: str = Field(min_length=2, max_length=4000)
    deviceModel: str | None = Field(default=None, max_length=100)
    softwareVersion: str | None = Field(default=None, max_length=60)
    connectionType: Literal["", "wifi", "ethernet", "usb"] | None = None
    clientPlatform: Literal["", "windows", "mac", "mobile", "other"] | None = None
    errorCode: str | None = Field(default=None, max_length=40)


class Adopt(Mutation):
    analysisId: str = Field(min_length=1, max_length=40)
    planVersion: int = Field(ge=1)


class Resolve(Mutation):
    resolution: str = Field(min_length=3, max_length=4000)


class ReviewKnowledge(Strict):
    decision: Literal["APPROVE", "REJECT"]
    requestId: str = Field(min_length=1, max_length=80)


class Extraction(Strict):
    category: Literal["APP", "NETWORK", "ACCOUNT", "HARDWARE", "UNKNOWN"]
    summary: str = Field(min_length=1, max_length=600)
    missingFields: list[Literal["deviceModel", "description", "softwareVersion", "connectionType"]] = (
        Field(max_length=3)
    )


class Diagnosis(Strict):
    summary: str = Field(min_length=1, max_length=800)
    steps: list[str] = Field(min_length=1, max_length=6)
    confidence: Literal["LOW", "MEDIUM", "HIGH"]
    needsHuman: bool
    evidenceIds: list[int] = Field(max_length=5)
    skillKey: str | None = None
    skillVersion: int | None = None


class Problem(Exception):
    def __init__(self, code, message, status=400, retryable=False):
        self.code, self.message, self.status, self.retryable = (
            code,
            message,
            status,
            retryable,
        )
        super().__init__(message)

    def json(self):
        return {"code": self.code, "message": self.message, "retryable": self.retryable}
