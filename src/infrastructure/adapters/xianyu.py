"""Convert local Xianyu records using the fields read by the legacy parser."""

import re
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from src.domain.models.game_account import GameAccountPayload, OS_ALIASES, SERVER_ALIASES


_LEGACY_FIELDS = {
    "platform_item_id": ("商品ID",),
    "title": ("商品标题",),
    "description": ("商品描述",),
    "price": ("当前售价", "商品价格"),
    "url": ("商品链接",),
    "shipping_region": ("发货地区",),
    "image_urls": ("商品图片列表", "商品主图链接", "商品主图"),
    "published_at": ("发布时间",),
    "server": ("游戏区服",),
    "os": ("操作系统", "系统"),
    "status": ("商品状态",),
}
_SEARCH_CONTENT_FIELDS = {
    "platform_item_id": ("itemId",),
    "title": ("title",),
    "price": ("price",),
    "shipping_region": ("area",),
    "image_urls": ("picUrl",),
}
_STATUS = {"在售": "active", "已售": "sold", "已下架": "delisted"}
_UNKNOWN = {"", "暂无", "未知", "null", "-", "—"}
_PLACEHOLDERS = {
    "platform_item_id": "未知id",
    "title": "未知标题",
    "price": "价格异常",
    "shipping_region": "地区未知",
    "url": "#",
    "published_at": "未知时间",
}
_PRICE = re.compile(
    r"(?:当前价\s*[:：]?\s*)?(?:[¥￥]\s*)?"
    r"([0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(\.[0-9]+)?\s*(万)?\s*元?"
)
_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}"
    r"(?::[0-9]{2}(?:\.[0-9]{1,6})?)?(?:Z|[+-](?:[01][0-9]|2[0-3]):?[0-5][0-9])?"
)
_GAME_REGION = re.compile(
    r"(?P<os>安卓|苹果|android|ios)?(?P<server>qq|微信|wechat|weixin)(?:[0-9]*区)?",
    re.IGNORECASE | re.ASCII,
)


class XianyuConversionError(ValueError):
    """A local Xianyu record has invalid or contradictory values."""


def _mapping_at(record: Mapping, *keys: str) -> Mapping:
    for key in keys:
        value = record.get(key)
        if not isinstance(value, Mapping):
            return {}
        record = value
    return record


def _select_fields(
    record: Mapping, fields: Mapping[str, tuple[str, ...]], prefix: str = ""
) -> dict[str, tuple[object, str]]:
    selected = {}
    for field, names in fields.items():
        for name in names:
            value = record.get(name)
            if value is None:
                continue
            if isinstance(value, str):
                text = value.strip().casefold()
                if text in _UNKNOWN or text == _PLACEHOLDERS.get(field):
                    continue
            selected[field] = (value, f"{prefix}{name}")
            break
    return selected


def _read_fields(record: Mapping) -> tuple[dict[str, tuple[object, str]], bool]:
    main = _mapping_at(record, "data", "item", "main")
    if main:
        prefix = "data.item.main."
        fields = _select_fields(
            _mapping_at(main, "exContent"), _SEARCH_CONTENT_FIELDS, f"{prefix}exContent."
        )
        fields.update(_select_fields(main, {"url": ("targetUrl",)}, prefix))
        fields.update(_select_fields(
            _mapping_at(main, "clickParam", "args"),
            {"published_at": ("publishTime",)},
            f"{prefix}clickParam.args.",
        ))
        return fields, True
    if "商品信息" in record:
        item = record["商品信息"]
        if not isinstance(item, Mapping):
            raise XianyuConversionError("商品信息须为 JSON 对象。")
        return _select_fields(item, _LEGACY_FIELDS, "商品信息."), False
    return _select_fields(record, _LEGACY_FIELDS), False


def _price(value: object) -> Decimal | None:
    if isinstance(value, list):
        parts = []
        for part in value:
            text = part.get("text") if isinstance(part, Mapping) else None
            if not isinstance(text, (str, Decimal)) and type(text) is not int:
                raise XianyuConversionError("当前售价的文本片段无效。")
            parts.append(str(text))
        value = "".join(parts)
    if isinstance(value, Decimal) or type(value) is int:
        return Decimal(value)
    if isinstance(value, str):
        text = value.strip()
        if text.casefold() in _UNKNOWN or text == "价格异常":
            return None
        if match := _PRICE.fullmatch(text):
            integer, fraction, ten_thousand = match.groups()
            amount = integer.replace(",", "") + (fraction or "")
            return Decimal(amount + ("e4" if ten_thousand else ""))
    raise XianyuConversionError("当前售价须为单一人民币金额。")


def _publish_time(value: object, *, epoch_ms: bool) -> tuple[datetime | None, str | None]:
    if not isinstance(value, str) and type(value) is not int:
        return None, None
    original = str(value)
    text = original.strip()
    if epoch_ms and re.fullmatch(r"[0-9]{1,15}", text):
        try:
            return datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=int(text)), original
        except OverflowError:
            return None, original
    if not epoch_ms and _TIMESTAMP.fullmatch(text):
        try:
            return datetime.fromisoformat(text), original
        except ValueError:
            pass
    return None, original


def _url(value: object, *, is_listing_link: bool = False) -> object:
    if isinstance(value, str):
        value = value.strip()
        if is_listing_link and value.startswith("fleamarket://"):
            return "https://www.goofish.com/" + value.removeprefix("fleamarket://")
        if value.startswith("//"):
            return f"https:{value}"
    return value


def _images(value: object) -> list[object]:
    urls = value if isinstance(value, list) else [value]
    return [_url(url) for url in urls]


def _game_region(value: object) -> tuple[str | None, str | None]:
    match = _GAME_REGION.fullmatch(value.strip()) if isinstance(value, str) else None
    if match is None:
        return None, None
    return SERVER_ALIASES[match["server"].casefold()], OS_ALIASES.get((match["os"] or "").casefold())


class XianyuAdapter:
    """Convert legacy result records or individual locally supplied search items."""

    SOURCE = "xianyu:offline:v1"

    def normalize(self, record: object) -> GameAccountPayload:
        if not isinstance(record, Mapping):
            raise XianyuConversionError("闲鱼商品记录须为 JSON 对象。")
        fields, is_search_item = _read_fields(record)
        item_id = fields.get("platform_item_id", (None, ""))[0]
        if not isinstance(item_id, str) and type(item_id) is not int:
            raise XianyuConversionError("商品ID须为非空字符串或精确整数。")

        values = {}
        sources = {}
        for field, (value, path) in fields.items():
            if field == "price":
                value = _price(value)
            elif field == "url":
                value = _url(value, is_listing_link=True)
            elif field == "image_urls":
                value = _images(value)
            elif field == "published_at":
                value, original = _publish_time(value, epoch_ms=is_search_item)
                if original is not None:
                    values["published_at_text"] = original
                    sources["published_at_text"] = [path]
            elif field == "server":
                value, region_os = _game_region(value)
                if region_os is not None:
                    values["os"] = region_os
                    sources["os"] = [path]
            elif field == "os":
                value = OS_ALIASES.get(value.strip().casefold()) if isinstance(value, str) else None
                if value is not None and "os" in values and values["os"] != value:
                    raise XianyuConversionError("游戏区服与操作系统字段冲突。")
            elif field == "status":
                value = _STATUS.get(value.strip()) if isinstance(value, str) else None
            if value is not None:
                values[field] = value
                sources.setdefault(field, []).append(path)

        return GameAccountPayload.model_validate({
            **values,
            "platform": "xianyu",
            "source": self.SOURCE,
            "field_sources": sources,
        })
