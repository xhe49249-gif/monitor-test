"""Map user-supplied Panzhi listing data without accessing the platform."""

import re
from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal

from src.domain.models.game_account import GameAccountPayload, Skin


_FIELD_NAMES = {
    "title": ("商品标题", "标题"),
    "description": ("商品描述", "描述"),
    "url": ("商品链接", "链接"),
    "skin_count": ("皮肤总数", "皮肤数量", "皮肤数"),
    "honor_collection_count": ("荣耀典藏", "荣耀典藏数量"),
    "wushuang_count": ("无双", "无双皮肤"),
    "premium_wushuang_count": ("珍品无双",),
    "legendary_count": ("传说", "传说皮肤"),
    "premium_legendary_count": ("珍品传说",),
    "epic_count": ("史诗", "史诗皮肤"),
    "star_legendary_count": ("星传说",),
    "hero_count": ("英雄数量", "英雄数"),
    "current_rank": ("当前段位", "段位"),
    "highest_rank": ("历史最高段位", "最高段位"),
    "skins_complete": ("皮肤清单完整",),
}
_STATUS_VALUES = {
    "active": "active", "已上架": "active", "上架": "active", "在售": "active",
    "sold": "sold", "已售": "sold", "已售出": "sold", "售出": "sold",
    "delisted": "delisted", "已下架": "delisted", "下架": "delisted",
}
_UNKNOWN = {"", "null", "未知", "暂无", "-", "—"}
_PRICE_PATTERN = re.compile(
    r"(?:(?:[¥￥]|CNY)\s*)?([0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(\.[0-9]+)?\s*元?",
    re.IGNORECASE,
)
_TIMESTAMP_PATTERN = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}"
    r"(?::[0-9]{2}(?:\.[0-9]{1,6})?)?(?:Z|[+-][0-9]{2}:?(?P<offset_minutes>[0-9]{2}))?"
)


class PanzhiConversionError(ValueError):
    """The offline listing contains an invalid or contradictory field."""


def _read(record: Mapping[str, object], *names: str, keep_text: bool = False) -> object:
    for name in names:
        value = record.get(name)
        if value is None:
            continue
        if isinstance(value, str):
            value = value.strip()
            if not value or (not keep_text and value.casefold() in _UNKNOWN):
                continue
        return value
    return None


def _price(value: object) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, Decimal) or type(value) is int:
        return Decimal(value)
    if isinstance(value, str) and (match := _PRICE_PATTERN.fullmatch(value)):
        units, fraction = match.groups()
        return Decimal(units.replace(",", "") + (fraction or ""))
    raise PanzhiConversionError("挂牌价格须为单一人民币金额，例如 ￥1,299.50。")


def _region_value(text: str, options: Mapping[str, tuple[str, ...]], field: str) -> str | None:
    matched = [value for value, aliases in options.items() if any(alias in text for alias in aliases)]
    if len(matched) > 1:
        raise PanzhiConversionError(f"{field}包含冲突的标记。")
    return matched[0] if matched else None


def _region(record: Mapping[str, object]) -> tuple[str | None, str | None]:
    server_text = _read(record, "区服", "游戏区服")
    os_text = _read(record, "系统", "操作系统")
    if any(value is not None and not isinstance(value, str) for value in (server_text, os_text)):
        raise PanzhiConversionError("区服和系统须为文本。")
    server_text = server_text.casefold() if isinstance(server_text, str) else ""
    os_text = os_text.casefold() if isinstance(os_text, str) else ""
    server = _region_value(server_text, {"qq": ("qq",), "wechat": ("微信", "wechat", "weixin")}, "区服")
    systems = {"android": ("安卓", "android"), "ios": ("苹果", "ios")}
    inline_os = _region_value(server_text, systems, "区服中的系统")
    explicit_os = _region_value(os_text, systems, "系统")
    if inline_os is not None and explicit_os is not None and inline_os != explicit_os:
        raise PanzhiConversionError("区服中的系统与系统字段冲突。")
    return server, explicit_os or inline_os


def _skin(entry: object, group: str | None = None) -> Skin:
    if isinstance(entry, str):
        return Skin(name=entry, quality=group)
    if not isinstance(entry, Mapping):
        raise PanzhiConversionError("皮肤明细每项须为皮肤名称或对象。")
    quality = _read(entry, "分类", "品质", "皮肤分类")
    if group is not None and quality is not None and group != quality:
        raise PanzhiConversionError("皮肤的分类字段与所在分组冲突。")
    return Skin.model_validate({
        "id": _read(entry, "ID", "皮肤ID"),
        "name": _read(entry, "名称", "皮肤名称", keep_text=True),
        "quality": quality if quality is not None else group,
        "rarity": _read(entry, "稀有度"),
        "limited": _read(entry, "限定", "是否限定"),
        "aliases": _read(entry, "别名"),
    })


def _skins(value: object) -> list[Skin] | None:
    if value is None:
        return None
    if isinstance(value, list):
        return [_skin(entry) for entry in value]
    if not isinstance(value, Mapping):
        raise PanzhiConversionError("皮肤明细须为数组或按原分类分组的对象。")
    skins = []
    for group, entries in value.items():
        if not isinstance(group, str) or not group.strip() or not isinstance(entries, list):
            raise PanzhiConversionError("皮肤明细的分组须有名称，且分组内容须为数组。")
        skins.extend(_skin(entry, group.strip()) for entry in entries)
    return skins


def _can_be_complete(account: GameAccountPayload) -> bool:
    assert account.skins is not None
    if account.skin_count is not None and account.skin_count != len(account.skins):
        return False
    ids = [skin.id for skin in account.skins if skin.id is not None]
    names = [skin.name.casefold() for skin in account.skins if skin.name is not None]
    return len(ids) == len(set(ids)) and len(names) == len(set(names))


def _published_at(value: object) -> datetime | None:
    # The input document also retains the exact text for calendar-only dates,
    # relative times and precision greater than datetime can represent.
    if not isinstance(value, str) or not (match := _TIMESTAMP_PATTERN.fullmatch(value)):
        return None
    if match["offset_minutes"] is not None and int(match["offset_minutes"]) >= 60:
        raise PanzhiConversionError("发布时间包含无效的时区偏移。")
    try:
        return datetime.fromisoformat(value)
    except ValueError as exc:
        raise PanzhiConversionError("发布时间包含无效的日期或时间。") from exc


class PanzhiAdapter:
    """Accept a local record keyed by the named Panzhi listing fields."""

    SOURCE = "panzhi:offline:v1"

    def normalize(self, record: object) -> GameAccountPayload:
        if not isinstance(record, Mapping):
            raise PanzhiConversionError("盼之商品记录须为 JSON 对象。")
        item_id = _read(record, "商品编号")
        if not isinstance(item_id, str) and type(item_id) is not int:
            raise PanzhiConversionError("商品编号不能为空，须为字符串或精确整数。")

        server, system = _region(record)
        fields = {
            name: _read(record, *aliases, keep_text=name in {"title", "description"})
            for name, aliases in _FIELD_NAMES.items()
        }
        nobility = _read(record, "贵族等级", "贵族")
        if isinstance(nobility, str):
            nobility = re.sub(r"^(?:贵族\s*|v\s*)|\s*级$", "", nobility, flags=re.IGNORECASE)
        status = _read(record, "商品状态", "状态")
        account = GameAccountPayload.model_validate({
            **fields,
            "platform": "panzhi",
            "platform_item_id": item_id,
            "source": self.SOURCE,
            "price": _price(_read(record, "挂牌价格", "挂牌价", "价格")),
            "server": server,
            "os": system,
            "nobility_level": nobility,
            "skins": _skins(_read(record, "皮肤明细")),
            "published_at": _published_at(_read(record, "发布时间", "商品发布时间", "上架时间")),
            "status": _STATUS_VALUES.get(status.casefold()) if isinstance(status, str) else None,
        })
        if account.skins_complete is True and not _can_be_complete(account):
            account.skins_complete = False
        return account
