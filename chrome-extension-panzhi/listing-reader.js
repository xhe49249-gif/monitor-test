// Chrome injects this function by value. Keep its dependencies inside the function.
function readPanzhiListings(doc = document, pageUrl = doc.location.href) {
  const result = (status) => ({ status, items: [], duplicates: 0, missingIds: 0 });
  const url = URL.parse(pageUrl);
  if (url?.protocol !== "http:" || url.hostname !== "127.0.0.1"
      || !/^\/tests\/fixtures\/[a-z0-9-]+\.html$/.test(url.pathname)
      || doc.documentElement.dataset.panzhiB1Fixture !== "/goodsList/7/6") {
    return result("unsupported_page");
  }

  function isRendered(element) {
    return element.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true, contentVisibilityAuto: true })
      && element.getClientRects().length > 0;
  }

  function readCard(card) {
    const fields = Array.from(card.querySelectorAll("[data-field]")).filter(isRendered);
    const element = (name) => fields.find((field) => field.dataset.field === name);
    const text = (name) => element(name)?.innerText?.replace(/\s+/g, " ").trim() || "";

    const id = text("id").match(/^(?:(?:商品)?编号\s*[:：]?\s*)?#?([A-Za-z0-9_-]{1,64})$/)?.[1];
    const price = text("price").match(
      /^(?:挂牌价(?:格)?\s*[:：]?\s*)?(?:(?:[¥￥]|CNY)\s*)?((?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?)\s*元?$/i,
    )?.[1];
    const skins = text("skin-count").match(
      /^(?:皮肤(?:数量|总数|数)?\s*[:：]?\s*)?([0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\s*(?:款|个|件|套))?(?:\s*皮肤)?$/,
    )?.[1];
    const count = skins ? Number(skins.replaceAll(",", "")) : null;

    const channel = text("channel");
    const system = `${channel} ${text("os")}`;
    const qq = /qq/i.test(channel);
    const wechat = /微信|wechat|weixin/i.test(channel);
    const android = /安卓|android/i.test(system);
    const ios = /苹果|ios/i.test(system);

    const listingOrigin = "https://www.pzds.com";
    const anchor = element("link");
    const href = anchor?.localName === "a" && anchor.getAttribute("href");
    const link = href ? URL.parse(href, listingOrigin) : null;
    const productLink = link?.origin === listingOrigin && !link.username && !link.password
      && /^\/goodsDetails\/[A-Za-z0-9_-]{1,64}\/6\/?$/.test(link.pathname)
      ? `${listingOrigin}${link.pathname}` : null;

    const image = element("image");
    const imageUrl = image?.localName === "img" && image.naturalWidth > 0
      ? URL.parse(image.currentSrc, url) : null;
    const productImage = imageUrl && ["http:", "https:"].includes(imageUrl.protocol)
      && !imageUrl.username && !imageUrl.password ? imageUrl.href : null;

    return {
      商品编号: id && !["-", "null"].includes(id.toLowerCase()) ? id : null,
      商品标题: text("title") || null,
      挂牌价格: price?.replaceAll(",", "") ?? null,
      商品链接: productLink,
      商品图片: productImage,
      区服: qq === wechat ? null : (qq ? "qq" : "wechat"),
      系统: android === ios ? null : (android ? "android" : "ios"),
      皮肤数量: Number.isSafeInteger(count) ? count : null,
    };
  }

  const lists = Array.from(doc.querySelectorAll("[data-panzhi-list]")).filter(isRendered);
  if (lists.length !== 1) {
    return result("unexpected_layout");
  }
  const [list] = lists;
  const cards = Array.from(list.querySelectorAll("[data-panzhi-card]")).filter(isRendered);
  const empty = Array.from(list.querySelectorAll("[data-panzhi-empty]")).some(isRendered);
  if (empty !== (cards.length === 0)) {
    return result("unexpected_layout");
  }

  const output = result("ok");
  const seenIds = new Set();
  for (const card of cards) {
    const item = readCard(card);
    if (Object.values(item).every((value) => value === null)) {
      return result("unexpected_layout");
    }
    if (item.商品编号 === null) {
      output.missingIds += 1;
    } else if (seenIds.has(item.商品编号)) {
      output.duplicates += 1;
      continue;
    } else {
      seenIds.add(item.商品编号);
    }
    output.items.push(item);
  }
  return output;
}
