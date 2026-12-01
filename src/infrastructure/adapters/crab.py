"""Normalize locally recorded Crab product-detail evidence."""

import re
from collections.abc import Mapping
from decimal import Decimal

from src.domain.models.game_account import GameAccountPayload


_SCHEMA = "crab_public_detail_sample_v1"
_RAW_FIELDS = {
    "display_code": "public_display_code",
    "title": "summary_excerpt",
    "published_at_text": "published_at_text",
}
_REPORT_FIELDS = {
    "current_rank": "段位",
    "hero_count": "英雄数量",
    "skin_count": "皮肤数量",
    "legendary_count": "传说皮肤数量",
    "wushuang_count": "无双皮肤数量",
    "honor_collection_count": "典藏皮肤数量",
    "premium_legendary_count": "珍品传说数量",
}
_PRICE = re.compile(r"(?:[¥￥]\s*)?([0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(\.[0-9]+)?\s*元?")
_EPIC_SUMMARY = re.compile(r"(?<!\S)史诗[ \t]*([0-9]{1,19})(?!\S)")


class CrabConversionError(ValueError):
    """The local detail record has an invalid structure or field."""


def _object(value: object, path: str) -> Mapping:
    if not isinstance(value, Mapping):
        raise CrabConversionError(f"{path} 须为 JSON 对象。")
    return value


def _array(value: object, path: str) -> list:
    if not isinstance(value, list):
        raise CrabConversionError(f"{path} 须为数组。")
    return value


def _price(value: object) -> Decimal | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, str) and (match := _PRICE.fullmatch(value.strip())):
        integer, fraction = match.groups()
        return Decimal(integer.replace(",", "") + (fraction or ""))
    raise CrabConversionError("raw.price_text 须为单一人民币挂牌金额。")


def _region(tags: object) -> dict[str, list[str]]:
    sources: dict[str, list[str]] = {}
    if tags is None:
        return sources
    for index, tag in enumerate(_array(tags, "raw.description_tags")):
        if not isinstance(tag, str):
            raise CrabConversionError("raw.description_tags 的每项须为文本。")
        path = f"raw.description_tags.{index}"
        tag = tag.strip().casefold()
        if tag == "qq苹果":
            sources.setdefault("server", []).append(path)
            sources.setdefault("os", []).append(path)
        elif re.fullmatch(r"手q[0-9]+区", tag):
            sources.setdefault("server", []).append(path)
    return sources


def _skin_groups(groups: object) -> tuple[list[dict] | None, dict[str, int]]:
    skins = None
    epic_counts: dict[str, int] = {}
    if groups is None:
        return skins, epic_counts

    for index, entry in enumerate(_array(groups, "raw.skin_groups")):
        path = f"raw.skin_groups.{index}"
        group = _object(entry, path)
        category = group.get("category")
        owned = group.get("owned")
        if category == "史诗皮肤" and owned is not None:
            if type(owned) is not int or owned < 0:
                raise CrabConversionError(f"{path}.owned 须为非负整数。")
            epic_counts[f"{path}.owned"] = owned

        examples = group.get("skin_examples")
        if examples is None:
            continue
        if skins is None:
            skins = []
        for skin_index, example in enumerate(_array(examples, f"{path}.skin_examples")):
            skin_path = f"{path}.skin_examples.{skin_index}"
            skin = _object(example, skin_path)
            name, hero = skin.get("name"), skin.get("hero")
            if not isinstance(name, str) or not name.strip():
                raise CrabConversionError(f"{skin_path}.name 须为非空皮肤名称。")
            aliases = [hero.strip() + name.strip()] if isinstance(hero, str) and hero.strip() else None
            skins.append({"name": name, "quality": category, "aliases": aliases})
    return skins, epic_counts


class CrabAdapter:
    """Convert the versioned public-detail sample using its raw evidence."""

    SOURCE = "pangxie:offline:v1"

    def normalize(self, record: object) -> GameAccountPayload:
        if not isinstance(record, Mapping) or record.get("schema") != _SCHEMA:
            raise CrabConversionError(f"螃蟹样本 schema 须为 {_SCHEMA}。")
        raw = _object(record.get("raw"), "raw")
        item_id = raw.get("path_item_id")
        if not isinstance(item_id, str) or not re.fullmatch(r"[0-9]+", item_id):
            raise CrabConversionError("raw.path_item_id 须为只含数字的字符串。")

        fields = {name: (raw.get(key), f"raw.{key}") for name, key in _RAW_FIELDS.items()}
        fields.update({
            "platform_item_id": (item_id, "raw.path_item_id"),
            "price": (_price(raw.get("price_text")), "raw.price_text"),
            "url": (record.get("source_url"), "source_url"),
        })
        summary = raw.get("report_summary")
        if summary is not None:
            report = _object(summary, "raw.report_summary")
            fields.update({
                name: (report.get(key), f"raw.report_summary.{key}")
                for name, key in _REPORT_FIELDS.items()
            })
            level = report.get("等级")
            if isinstance(level, str) and (match := re.fullmatch(r"贵族\s*([0-9]{1,19})\s*级", level.strip())):
                fields["nobility_level"] = (int(match[1]), "raw.report_summary.等级")

        values = {name: value for name, (value, _) in fields.items() if value is not None}
        sources = {name: [path] for name, (_, path) in fields.items() if name in values}
        region_sources = _region(raw.get("description_tags"))
        for field, value in (("server", "qq"), ("os", "ios")):
            if field in region_sources:
                values[field] = value
                sources[field] = region_sources[field]

        skins, group_counts = _skin_groups(raw.get("skin_groups"))
        if skins is not None:
            values.update(skins=skins, skins_complete=False)
            sources["skins"] = ["raw.skin_groups"]

        epic_counts = {}
        title = raw.get("summary_excerpt")
        if isinstance(title, str) and (match := _EPIC_SUMMARY.search(title)):
            epic_counts["raw.summary_excerpt"] = int(match[1])
        epic_counts.update(group_counts)
        if epic_counts:
            sources["epic_count"] = list(epic_counts)
            if len(set(epic_counts.values())) == 1:
                values["epic_count"] = next(iter(epic_counts.values()))
            else:
                reason = "商品简介与验号报告的史诗皮肤数量不一致。"
                if "raw.summary_excerpt" not in epic_counts:
                    reason = "验号报告中的史诗皮肤数量不一致。"
                values["field_conflicts"] = {"epic_count": {"values": epic_counts, "reason": reason}}

        return GameAccountPayload.model_validate({
            **values,
            "platform": "pangxie",
            "source": self.SOURCE,
            "field_sources": sources,
        })
