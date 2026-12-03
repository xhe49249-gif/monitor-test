"""Account notification settings and durable delivery records."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


ImportantAccountField = Literal[
    "title", "status", "server", "os", "skin_count", "honor_collection_count",
    "wushuang_count", "legendary_count", "epic_count", "hero_count", "nobility_level",
    "current_rank", "highest_rank", "skins",
]
AccountNotificationEventType = Literal["first_match", "price_drop", "important_change"]
NotificationMoney = Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]
NotificationPercentage = Annotated[Decimal, Field(ge=0, le=100, allow_inf_nan=False)]


class AccountNotificationGlobalSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False


class AccountNotificationDeliveryState(BaseModel):
    paused: bool
    in_flight: int = Field(ge=0)


class AccountPlanNotificationSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    notify_first_match: bool = True
    notify_price_drop: bool = False
    min_drop_amount: NotificationMoney | None = None
    min_drop_percent: NotificationPercentage | None = None
    target_price: NotificationMoney | None = None
    important_fields: list[ImportantAccountField] = Field(default_factory=list, max_length=14)


class AccountNotificationEvent(BaseModel):
    id: int
    plan_id: int
    account_id: int
    observation_id: int
    event_type: AccountNotificationEventType
    status: Literal["pending", "sending", "sent", "failed"]
    created_at: datetime
    attempt_count: int
    last_error: str | None = None
    title: str
    body: str
    url: str | None = None


class AccountNotificationAttempt(BaseModel):
    attempt_number: int
    started_at: datetime
    finished_at: datetime | None = None
    success: bool | None = None
    message: str | None = None
