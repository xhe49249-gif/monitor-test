"""Shared skin labels for the monitoring-plan picker and its rule evaluator."""
import re

_QUALITIES = {
    "荣耀皮肤": "荣耀典藏", "荣耀典藏皮肤": "荣耀典藏",
    "无双皮肤": "无双", "珍品无双皮肤": "珍品无双",
    "传说皮肤": "传说", "珍品传说皮肤": "珍品传说",
    "史诗皮肤": "史诗", "星传说皮肤": "星传说",
    "其它皮肤": "其他皮肤",
}


def skin_quality(label: str | None) -> str | None:
    return _QUALITIES.get(label, label)


def skin_names(name: str | None, source: str | None) -> tuple[str, ...]:
    if not name:
        return ()
    if source != "panzhi:web:v1" or "_" not in name:
        return (name,)
    # Early web observations retained hero_skin pairs, sometimes joined by spaces.
    pairs = re.split(r"\s+(?=[^\s，、,_]+_)", name)
    return tuple(pair.partition("_")[2].strip() or pair.strip() for pair in pairs)

