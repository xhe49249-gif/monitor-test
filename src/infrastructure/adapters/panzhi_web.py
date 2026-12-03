"""Read publicly displayed Honor of Kings listings on Panzhi."""
import re
from html.parser import HTMLParser
from urllib.parse import urlsplit

from src.infrastructure.adapters.panzhi import PanzhiAdapter
from src.infrastructure.adapters.panzhi_listing_time import extract_listing_time

BASE = "https://www.pzds.com"
LIST_URL = BASE + "/goodsList/7/6"
ITEM_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
DETAIL_PATH = re.compile(r"/goodsDetails/([A-Za-z0-9_-]{1,64})/6/?")
LIVE_SOURCE = "panzhi:web:v1"
PREMIUM_SKIN_FIELDS = {"珍品无双": "premium_wushuang_count", "珍品传说": "premium_legendary_count"}


def skin_group_details(value):
    parts = value.strip().split(maxsplit=1)
    if not parts or not re.fullmatch(r"[0-9]{1,9}", parts[0]):
        return None, []
    count = int(parts[0])
    if not count or len(parts) < 2:
        return count, []
    names = re.split(r"[（(]具体请以", parts[1], maxsplit=1)[0]
    entries = []
    for token in re.split(r"[，、,]|\s+(?=[^\s，、,_]+_)", names):
        full = token.strip()
        if not full or len(full) > 500:
            continue
        hero, _, name = full.partition("_")
        entries.append({"名称": name or full, "别名": [full] if hero and name else []})
    return count, entries


class ListingLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.items = {}

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        href = dict(attrs).get("href") or ""
        url = urlsplit(href)
        match = DETAIL_PATH.fullmatch(url.path)
        if match and (not url.netloc or url.netloc == "www.pzds.com"):
            self.items[match[1]] = None


class DetailPage(HTMLParser):
    def __init__(self, item_id):
        super().__init__()
        self.item_id = item_id
        self.meta = ""
        self.title_parts = []
        self.description = ""
        self.in_heading = False
        self.detail_text = []
        self._ignored_tags = []

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "template", "noscript"}:
            self._ignored_tags.append(tag)
        if self._ignored_tags:
            return
        if tag == "h1":
            self.in_heading = True
        if tag == "meta":
            attr = dict(attrs)
            if attr.get("name") == "description":
                self.meta = attr.get("content") or ""

    def handle_endtag(self, tag):
        if self._ignored_tags:
            if tag == self._ignored_tags[-1]:
                self._ignored_tags.pop()
            return
        if tag == "h1":
            self.in_heading = False

    def handle_data(self, data):
        if self._ignored_tags:
            return
        if self.in_heading:
            self.title_parts.append(data.strip())
        if re.match(re.escape(self.item_id) + r"\s*号\s*【", data.lstrip()):
            self.description = data.strip()
        elif not self.in_heading and (text := data.strip()):
            self.detail_text.append(text)

    def record(self):
        identity = re.search(r"商品编号\s*([A-Za-z0-9_-]+)", self.meta)
        price = re.search(r"售价[：:]\s*[¥￥]?\s*(\d+(?:\.\d+)?)(?=\s*(?:元|[，,。]|$))", self.meta)
        if "王者荣耀" not in self.meta or not identity or identity[1] != self.item_id or not price:
            raise ValueError("无法确认王者荣耀商品编号或挂牌价格")
        title = " ".join(part for part in self.title_parts if part)
        data = {
            "商品编号": self.item_id, "商品标题": title[:500] or self.item_id,
            "商品链接": f"{BASE}/goodsDetails/{self.item_id}/6",
            "挂牌价格": price[1], "商品描述": self.description[:30000],
        }
        fields = dict(re.findall(r"【([^】]+)】\s*([^【]*)", self.description))
        for field in ("区服", "段位", "英雄数量", "皮肤数量", "贵族等级"):
            value = fields.get(field, "").strip()
            if field in ("英雄数量", "皮肤数量") and not value.isdecimal():
                continue
            if field == "贵族等级" and not re.fullmatch(r"(?:贵族|[vV])?\s*\d+级?", value):
                continue
            if value:
                data[field] = value
        skin_groups = {}
        for label, value in fields.items():
            quality = label.removesuffix("皮肤")
            if not label.endswith("皮肤") and quality not in PREMIUM_SKIN_FIELDS:
                continue
            count, entries = skin_group_details(value)
            if count is None:
                continue
            if quality in PREMIUM_SKIN_FIELDS:
                data[quality] = count
            elif label in ("传说皮肤", "史诗皮肤", "无双皮肤"):
                data[label] = count
            else:
                quality = label
            if entries:
                skin_groups[quality] = entries
        if skin_groups:
            data["皮肤明细"] = skin_groups
        data["皮肤清单完整"] = False
        return data


def parse_detail(item_id, html):
    page = DetailPage(item_id)
    page.feed(html)
    record = page.record()
    account = PanzhiAdapter().normalize(record)
    published_at, published_at_text = extract_listing_time(page.detail_text)
    if published_at is not None:
        record["上架时间"] = published_at_text
        account.published_at = published_at
        account.published_at_text = published_at_text
    account.source = LIVE_SOURCE
    return record, account
