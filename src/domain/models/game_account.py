"""平台无关的王者荣耀挂牌及皮肤数据。"""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import (
    AnyHttpUrl,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)


InputMethod = Literal["manual", "csv", "json"]
MANAGED_ACCOUNT_PLATFORMS = ("panzhi", "pangxie")
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


def _blank_to_none(value):
    return None if isinstance(value, str) and not value.strip() else value


def _count_from_text(value):
    if isinstance(value, str):
        text = value.strip()
        digits = text[1:] if text.startswith(("+", "-")) else text
        if len(digits) <= 19 and digits.isascii() and digits.isdecimal():
            return int(text)
    return value


def _identifier_as_text(value):
    return str(value) if type(value) is int else value


def _boolean_from_text(value):
    if isinstance(value, str):
        return {"true": True, "false": False, "1": True, "0": False}.get(
            value.strip().casefold(), value
        )
    return value


Count = Annotated[int, Field(strict=True, ge=0, le=2**63 - 1), BeforeValidator(_count_from_text)]
KnownBoolean = Annotated[bool, Field(strict=True), BeforeValidator(_boolean_from_text)]
Price = Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]
Identifier = Annotated[Label, BeforeValidator(_identifier_as_text)]

PLATFORM_ALIASES = {"闲鱼": "xianyu", "盼之": "panzhi", "螃蟹": "pangxie", "螃蟹账号": "pangxie"}
SERVER_ALIASES = {"微信": "wechat", "weixin": "wechat", "qq": "qq", "wechat": "wechat"}
OS_ALIASES = {"安卓": "android", "苹果": "ios", "android": "android", "ios": "ios"}


class Skin(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: Identifier | None = None
    name: Label | None = None
    quality: Label | None = None
    rarity: Label | None = None
    limited: KnownBoolean | None = None
    aliases: list[Label] | None = None

    @field_validator("*", mode="before")
    @classmethod
    def normalize_blank_values(cls, value):
        return _blank_to_none(value)

    @model_validator(mode="after")
    def validate_identity(self):
        if self.id is None and self.name is None:
            raise ValueError("皮肤至少需要 ID 或名称。")
        return self


class AccountFieldConflict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    values: dict[Label, Count]
    reason: Label


class GameAccountPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    platform: Label | None = None
    platform_item_id: Identifier | None = None
    display_code: Label | None = None
    title: Label | None = None
    description: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=30_000)
    ] | None = None
    price: Price | None = None
    url: AnyHttpUrl | None = None
    image_urls: list[AnyHttpUrl] | None = None
    shipping_region: Label | None = None
    server: Label | None = None
    os: Label | None = None
    skin_count: Count | None = None
    skins: list[Skin] | None = None
    skins_complete: KnownBoolean | None = None
    honor_collection_count: Count | None = None
    wushuang_count: Count | None = None
    premium_wushuang_count: Count | None = None
    legendary_count: Count | None = None
    premium_legendary_count: Count | None = None
    star_legendary_count: Count | None = None
    epic_count: Count | None = None
    hero_count: Count | None = None
    nobility_level: Count | None = None
    current_rank: Label | None = None
    highest_rank: Label | None = None
    published_at: datetime | None = None
    published_at_text: Annotated[str, StringConstraints(max_length=500)] | None = None
    status: Label | None = None
    source: Label | None = None
    field_sources: dict[Label, list[Label]] | None = None
    field_conflicts: dict[Label, AccountFieldConflict] | None = None
    updated_at: datetime | None = None

    @field_validator("*", mode="before")
    @classmethod
    def normalize_blank_values(cls, value):
        return _blank_to_none(value)

    @field_validator("platform")
    @classmethod
    def normalize_platform(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return PLATFORM_ALIASES.get(value, value.casefold())

    @field_validator("server", "os")
    @classmethod
    def normalize_aliases(cls, value: str | None, info) -> str | None:
        if value is None:
            return None
        aliases = SERVER_ALIASES if info.field_name == "server" else OS_ALIASES
        return aliases.get(value.casefold(), value)

    @model_validator(mode="after")
    def validate_skin_completeness(self):
        if self.skins_complete is True and self.skins is None:
            raise ValueError("标记皮肤清单完整时，请提供清单。没有皮肤可填写空列表。")
        return self


class GameAccount(GameAccountPayload):
    first_seen_at: datetime | None = None
    id: int
    observation_id: int
    input_method: InputMethod


class AccountObservation(BaseModel):
    observation_id: int
    input_method: InputMethod
    input_row: int
    received_at: datetime
    price: Price | None = None
    url: AnyHttpUrl | None = None
    status: Label | None = None
    source: Label | None = None
    captured_at: datetime | None = None
    capture_stage: Literal["list", "detail"] | None = None
