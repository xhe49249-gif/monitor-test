"""Convert local B2 Chrome exports without changing the generic Panzhi adapter."""

from collections.abc import Mapping
from typing import Literal
from urllib.parse import urlsplit

from src.domain.models.game_account import GameAccountPayload
from src.infrastructure.adapters.panzhi import PanzhiAdapter, PanzhiConversionError
from src.infrastructure.adapters.panzhi_web import DETAIL_PATH, ITEM_ID


LIST_SOURCE = "panzhi:extension:b2-list"
DETAIL_SOURCE = "panzhi:extension:b2-detail"
_DETAIL_FIELDS = {"皮肤明细", "分类数量来源", "分类数量差异", "已读取皮肤名称数", "皮肤清单完整", "发布时间"}
_CATEGORY_FIELDS = {
    "荣耀典藏": "honor_collection_count",
    "无双": "wushuang_count",
    "珍品无双": "premium_wushuang_count",
    "传说": "legendary_count",
    "珍品传说": "premium_legendary_count",
    "史诗": "epic_count",
    "星传说": "star_legendary_count",
}
_RAW_FIELDS = {
    "商品编号": "platform_item_id",
    "商品标题": "title",
    "挂牌价格": "price",
    "商品链接": "url",
    "商品图片": "image_urls",
    "区服": "server",
    "系统": "os",
    "皮肤数量": "skin_count",
    "皮肤明细": "skins",
    "皮肤清单完整": "skins_complete",
    "英雄数量": "hero_count",
    "贵族等级": "nobility_level",
    "段位": "current_rank",
    "发布时间": "published_at",
    **_CATEGORY_FIELDS,
}


def _skin_entries(groups: object) -> tuple[list[dict[str, str]], bool]:
    if not isinstance(groups, list):
        raise PanzhiConversionError("扩展皮肤明细须为分组数组。")

    entries = []
    counts_agree = True
    categories = set()
    for group in groups:
        if not isinstance(group, Mapping):
            raise PanzhiConversionError("扩展皮肤分组须为 JSON 对象。")
        category, names = group.get("分类"), group.get("名称")
        if not isinstance(category, str) or not category.strip() or not isinstance(names, list):
            raise PanzhiConversionError("扩展皮肤分组须包含分类和名称数组。")
        if any(not isinstance(name, str) or not name.strip() for name in names):
            raise PanzhiConversionError("扩展皮肤名称须为非空文本。")
        category = category.strip()
        owned, available = group.get("已拥有"), group.get("分类总数")
        counts_agree &= (
            category not in categories and type(owned) is int and owned == len(names)
            and type(available) is int and available >= owned
        )
        categories.add(category)
        entries.extend({"分类": category, "名称": name} for name in names)
    return entries, counts_agree


def _quantity_conflicts(record: Mapping) -> dict[str, dict]:
    differences = record.get("分类数量差异")
    if differences is None:
        return {}
    if not isinstance(differences, list):
        raise PanzhiConversionError("扩展分类数量差异须为数组。")

    conflicts = {}
    for index, change in enumerate(differences):
        if not isinstance(change, Mapping) or not isinstance(change.get("分类"), str):
            raise PanzhiConversionError("扩展分类数量差异须包含分类。")
        field = _CATEGORY_FIELDS.get(change["分类"])
        if field is None:
            continue  # The original observation retains groups outside the unified model.
        title, assets = change.get("商品标题"), change.get("资产区")
        if any(type(value) is not int or value < 0 for value in (title, assets)):
            raise PanzhiConversionError("扩展分类数量差异的两项数量须为非负整数。")
        if field in conflicts:
            raise PanzhiConversionError("扩展分类数量差异含重复分类。")
        if title != assets:
            path = f"分类数量差异.{index}"
            conflicts[field] = {
                "values": {f"{path}.商品标题": title, f"{path}.资产区": assets},
                "reason": "商品标题与游戏资产区的皮肤数量不一致。",
            }
    return conflicts


class PanzhiExtensionAdapter:
    """Translate rows emitted by the B2 extension into unified observations."""

    def normalize(self, record: object, *, stage: Literal["list", "detail"] | None = None) -> GameAccountPayload:
        if not isinstance(record, Mapping):
            raise PanzhiConversionError("盼之扩展商品记录须为 JSON 对象。")

        adapter_input = dict(record)
        if record.get("皮肤明细") is not None:
            entries, counts_agree = _skin_entries(record["皮肤明细"])
            adapter_input["皮肤明细"] = entries
            if record.get("皮肤清单完整") is True:
                adapter_input["皮肤清单完整"] = counts_agree and all(
                    type(record.get(key)) is int and record[key] == len(entries)
                    for key in ("皮肤数量", "已读取皮肤名称数")
                )

        payload = PanzhiAdapter().normalize(adapter_input)
        item_id = payload.platform_item_id
        if not ITEM_ID.fullmatch(item_id):
            raise PanzhiConversionError("盼之扩展商品编号格式不合法。")
        if payload.url is not None:
            link = urlsplit(str(payload.url))
            match = DETAIL_PATH.fullmatch(link.path)
            if link.scheme != "https" or link.netloc != "www.pzds.com" or not match or match[1] != item_id:
                raise PanzhiConversionError("盼之扩展商品链接与商品编号不一致。")

        values = payload.model_dump()
        image = record.get("商品图片")
        if image is not None:
            values["image_urls"] = [image]
        published = record.get("发布时间")
        if isinstance(published, str) and published.strip():
            values["published_at_text"] = published

        sources = {field: [raw] for raw, field in _RAW_FIELDS.items() if values.get(field) is not None}
        if values["published_at_text"] is not None:
            sources["published_at_text"] = ["发布时间"]
        categories = record.get("分类数量来源")
        if isinstance(categories, Mapping):
            for category, field in _CATEGORY_FIELDS.items():
                if field in sources and categories.get(category) in ("商品标题", "资产区"):
                    sources[field].append(f"分类数量来源.{category}")
        conflicts = _quantity_conflicts(record)
        for field, evidence in conflicts.items():
            values[field] = None  # Ambiguous quantities must evaluate as unknown.
            sources[field] = list(evidence["values"])

        is_detail = stage == "detail" or (stage is None and bool(_DETAIL_FIELDS.intersection(record)))
        source = DETAIL_SOURCE if is_detail else LIST_SOURCE
        field_sources = {field: [f"{source}.{path}" for path in paths] for field, paths in sources.items()}
        return GameAccountPayload.model_validate({
            **values, "source": source, "field_sources": field_sources, "field_conflicts": conflicts or None,
        })
