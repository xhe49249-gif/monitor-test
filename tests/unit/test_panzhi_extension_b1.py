import json
import shutil
import subprocess
from decimal import Decimal
from pathlib import Path

import pytest

from src.infrastructure.adapters.panzhi import PanzhiAdapter, PanzhiConversionError


@pytest.fixture(scope="module")
def exported_listings():
    node = shutil.which("node")
    if node is None:
        pytest.skip("盼之扩展离线联测需要 Node.js 和本机 Chrome。")

    root = Path(__file__).resolve().parents[2]
    driver = root / "chrome-extension-panzhi" / "tests" / "browser-tests.mjs"
    result = subprocess.run(
        [node, str(driver), "--print-json"],
        cwd=root,
        capture_output=True,
        encoding="utf-8",
        timeout=45,
    )
    if result.returncode == 77:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr or result.stdout
    records = json.loads(result.stdout)
    assert isinstance(records, list)
    return records


def test_normalizes_exported_listings_with_panzhi_adapter(exported_listings):
    adapter = PanzhiAdapter()
    records = [record for record in exported_listings if record["商品编号"] is not None]
    first, second, third = [adapter.normalize(record) for record in records]

    assert [account.platform_item_id for account in (first, second, third)] == ["PZ001", "PZ002", "PZ003"]
    assert (first.platform, first.source, first.title) == ("panzhi", adapter.SOURCE, "荣耀典藏·王者账号")
    assert first.price.as_tuple() == Decimal("1234.50").as_tuple()
    assert str(first.url) == "https://www.pzds.com/goodsDetails/PZ001/6"
    assert (first.server, first.os, first.skin_count) == ("qq", "android", 120)
    assert (second.server, second.os, second.skin_count) == ("wechat", "ios", 0)
    assert second.price is None
    assert (third.server, third.os, third.skin_count, third.price) == ("qq", "ios", None, Decimal("500"))


def test_preserves_missing_listing_ids_for_review(exported_listings):
    records = [record for record in exported_listings if record["商品编号"] is None]
    assert [record["商品标题"] for record in records] == ["无编号但可查看", "无编号也无链接"]
    assert records[0]["商品链接"]
    assert records[1]["商品链接"] is None
    for record in records:
        with pytest.raises(PanzhiConversionError, match="商品编号不能为空"):
            PanzhiAdapter().normalize(record)


def test_export_keeps_image_outside_existing_adapter_mapping(exported_listings):
    first = exported_listings[0]
    assert isinstance(first["商品图片"], str) and first["商品图片"]
    assert PanzhiAdapter().normalize(first).image_urls is None
