// Chrome injects this function by value, so all reader helpers are local.
function readPanzhiPage(doc = document, pageUrl = doc.location.href) {
  const panzhiOrigin = "https://www.pzds.com";
  const detailPath = /^\/goodsDetails\/([A-Za-z0-9_-]{1,64})\/6\/?$/;
  const url = URL.parse(pageUrl);
  const routeItemId = url?.pathname.match(detailPath)?.[1];
  const page = url?.pathname.replace(/\/$/, "") === "/goodsList/7/6" ? "list" : routeItemId ? "detail" : null;
  if (url?.origin !== panzhiOrigin || url.username || url.password || !page) {
    return { status: "unsupported_page", page: null, evidence: null };
  }

  const excluded = "script, style, template, noscript, input, select, textarea, [contenteditable], [hidden]";
  const accessCheck = /^(?:访问验证|访问受限|访问被拒绝|拒绝访问|请(?:先)?完成(?:访问|安全|人机|身份|滑块)?验证|请(?:按住|拖动|滑动)滑块.{0,20}|(?:安全|人机|滑块|图形)验证(?:失败|未通过)?|(?:请输入|请填写)?(?:图形|图片|安全|短信)?验证码(?:错误|不正确)?|验证(?:失败|未通过)|(?:请求|访问|操作)(?:过于)?频繁|请求过多|Too Many Requests|Forbidden)(?:[。！!，,：:].*)?$/i;
  const loginCheck = /^(?:请先登录(?:后(?:查看|操作|继续))?|您(?:尚未登录|的登录已失效)|登录已过期|请重新登录|请登录(?:后(?:查看|继续))?|登录后(?:查看更多商品|查看商品详情|查看完整信息|查看全部商品))(?:[。！!，,：:].*)?$/;
  const privateLabel = /(?:卖家(?:昵称|账号|信息)|用户(?:昵称|账号|信息)|手机号(?:码)?|联系电话|联系方式|身份证(?:号码)?|微信号|微信账号|QQ号|QQ账号|密码|验证码|电子邮箱|收货地址)/i;
  function rendered(element) {
    if (!element || element.closest(excluded) || !element.getClientRects().length) return false;
    if (typeof element.checkVisibility === "function") {
      return element.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true, contentVisibilityAuto: true });
    }
    const style = getComputedStyle(element);
    return style.visibility === "visible" && style.opacity !== "0";
  }
  const visible = (element) => rendered(element) && !element.closest("form");
  const tidy = (text) => text.replace(/\s+/g, " ").trim();

  function accessStatus() {
    const verifyFrame = Array.from(doc.querySelectorAll("iframe")).some((frame) => rendered(frame)
      && /验证码|验证|captcha|geetest/i.test(["title", "id", "name"].map((name) => frame.getAttribute(name)).join(" ")));
    if (verifyFrame) return "verification_required";
    let loginRequired = false;
    for (const element of doc.querySelectorAll("body *")) {
      if ((element.children.length && !element.matches("[role='dialog'], [role='alert'], dialog, .el-message"))
          || !rendered(element)) continue;
      const lines = (element.innerText ?? "").split("\n").map(tidy);
      if (lines.some((line) => accessCheck.test(line))) return "verification_required";
      loginRequired ||= lines.some((line) => loginCheck.test(line));
    }
    return loginRequired ? "login_required" : null;
  }

  const obstruction = accessStatus();
  if (obstruction) return { status: obstruction, page, evidence: null };

  function cleanText(text) {
    return privateLabel.test(text) ? "" : text
      .replace(/[\w.+-]+@[\w.-]+\.[a-z]{2,}/gi, "[已省略]")
      .replace(/(?<![\w-])(?:\+?86\s*[- ]?)?1[3-9](?:[ -]?\d){9}(?![\w-])/g, "[已省略]");
  }

  function readText(element, limit) {
    return cleanText(tidy(element?.innerText ?? "")).slice(0, limit);
  }

  function textOf(scope, selector, limit) {
    return readText(Array.from(scope.querySelectorAll(selector)).find(visible), limit);
  }

  function productLink(anchor) {
    if (!visible(anchor)) return null;
    const link = URL.parse(anchor.getAttribute("href"), url);
    const itemId = link?.pathname.match(detailPath)?.[1];
    if (link?.origin !== panzhiOrigin || link.username || link.password || !itemId) return null;
    return { anchor, itemId, url: `${link.origin}${link.pathname}` };
  }

  function productImage(scope) {
    for (const image of scope.querySelectorAll("img.el-image__inner")) {
      if (!visible(image) || !image.naturalWidth || !image.currentSrc) continue;
      const source = URL.parse(image.currentSrc, url);
      if (source?.protocol !== "https:" || source.username || source.password) continue;
      return `${source.origin}${source.pathname}`;
    }
    return null;
  }

  const sourceUrl = `${url.origin}${url.pathname}`;

  if (page === "list") {
    const products = Array.from(doc.querySelectorAll(".goods-list a[href*='/goodsDetails/']"))
      .map(productLink).filter(Boolean);
    const distinct = new Map();
    for (const product of products) {
      if (!distinct.has(product.itemId)) distinct.set(product.itemId, product);
    }

    function readPrice(anchor) {
      const amountPattern = /[¥￥]\s*((?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]{1,2})?)(?![0-9.,])/g;
      for (const selector of ["div.newGoodsList_box_pir", "div.newGoodsList_box_pir_wrap", null]) {
        const text = selector ? textOf(anchor, selector, 140) : readText(anchor, 800);
        const amounts = new Set(Array.from(text.matchAll(amountPattern), (match) => match[1].replaceAll(",", "")));
        if (amounts.size) return amounts.size === 1 ? amounts.values().next().value : null;
      }
      return null;
    }

    const items = Array.from(distinct.values(), ({ anchor, itemId, url: itemUrl }) => {
      const title = textOf(anchor, ".title-text", 600) || textOf(anchor, "h4.ellipsis-3", 600);
      const region = textOf(anchor, "p.newGoodsList_box_info_bottom_qf span", 48);
      const qq = /qq/i.test(region);
      const wechat = /微信|wechat/i.test(region);
      const android = /安卓|android/i.test(region);
      const ios = /苹果|ios/i.test(region);
      const skins = title.match(/皮肤(?:数量|总数|数)\s*[:：]?\s*([0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)/)?.[1];
      const skinCount = skins ? Number(skins.replaceAll(",", "")) : null;
      return {
        商品编号: itemId,
        商品标题: title || null,
        挂牌价格: readPrice(anchor),
        商品链接: itemUrl,
        商品图片: productImage(anchor),
        区服: qq === wechat ? null : qq ? "qq" : "wechat",
        系统: android === ios ? null : android ? "android" : "ios",
        皮肤数量: Number.isSafeInteger(skinCount) ? skinCount : null,
      };
    });
    const empty = !products.length && Array.from(doc.querySelectorAll(".goods-list *")).some((element) =>
      !element.children.length && visible(element)
      && /^(?:暂无(?:相关)?商品|未找到相关商品|没有找到相关商品|暂无数据)$/.test(readText(element, 30)));
    return {
      status: products.length || empty ? "ok" : "unrecognized_layout",
      page,
      items,
      duplicates: products.length - items.length,
      missingIds: 0,
      evidence: {
        url: sourceUrl,
        detailLinkCount: products.length,
        distinctProductCount: distinct.size,
        itemIdSource: "detail_link_path",
        empty,
      },
    };
  }

  function countValue(raw) {
    if (!raw) return null;
    const number = Number(raw.replaceAll(",", ""));
    return Number.isSafeInteger(number) ? number : null;
  }

  const title = textOf(doc, ".goods-info h1", 1400);
  const metadata = Array.from(doc.querySelectorAll(".goods-info .on-type-wrap .on"))
    .filter(visible).map((element) => readText(element, 180));
  const displayedId = metadata.map((text) => text.match(/^商品编号\s*[:：]?\s*([A-Za-z0-9_-]{1,64})$/)?.[1])
    .find(Boolean);
  if (!title || displayedId !== routeItemId) {
    return { status: "unrecognized_layout", page, detail: null, evidence: { url: sourceUrl, routeItemId, displayedId: displayedId ?? null } };
  }

  const price = textOf(doc, ".goods-info .price-wrap .price-text", 80)
    .match(/^(?:[¥￥]\s*)?((?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]{1,2})?)\s*元?$/)?.[1];
  const region = metadata.find((text) => /^游戏区服\s*[:：]?\s*王者荣耀/.test(text)) ?? "";
  const qq = /qq/i.test(region);
  const wechat = /微信|wechat/i.test(region);
  const android = /安卓|android/i.test(region);
  const ios = /苹果|ios/i.test(region);
  const published = metadata.map((text) => text.match(/^(?:上架|发布)时间\s*[:：]?\s*([0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}(?::[0-9]{2})?)$/)?.[1])
    .find(Boolean) ?? null;
  const rank = title.match(/(?:^|[\s|｜，、】])((?:倔强青铜|秩序白银|荣耀黄金|尊贵铂金|永恒钻石|至尊星耀|最强王者|无双王者|荣耀王者|传奇王者|至圣王者)(?:\s*(?:[IVXⅠⅡⅢⅣⅤ]+|[0-9]+星))?)$/)?.[1] ?? null;
  const labeledCount = (labels) => countValue(title.match(new RegExp(`(?:^|[\\s|｜，、【])(?:${labels})\\s*[:：]?\\s*([0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)`))?.[1]);

  const skinTabActive = textOf(doc, ".filter-INDEX .name.active", 40) === "皮肤";
  const skinDetails = [];
  if (skinTabActive) {
    for (const group of doc.querySelectorAll(".filter-data .source-container")) {
      if (!visible(group)) continue;
      const category = textOf(group, ".title-wrapper .name", 60);
      if (!category) continue;
      const tally = textOf(group, ".title-wrapper .count", 40).match(/^([0-9]+)\s*[/／]\s*([0-9]+)$/);
      const names = Array.from(group.querySelectorAll(".scroll-item_name")).filter(visible)
        .map((element) => readText(element, 100)).filter(Boolean);
      skinDetails.push({ 分类: category, 已拥有: countValue(tally?.[1]), 分类总数: countValue(tally?.[2]), 名称: names });
    }
  }

  const skinCount = labeledCount("皮肤数量|皮肤总数|皮肤数");
  const counts = {};
  const countSources = {};
  const countConflicts = [];
  for (const category of ["荣耀典藏", "无双", "珍品无双", "传说", "珍品传说", "史诗"]) {
    const titleCount = labeledCount(`${category}(?:皮肤(?:数量|数)?)?`);
    const assetCount = skinDetails.find((group) => group.分类 === category || group.分类 === category + "皮肤")?.已拥有 ?? null;
    counts[category] = assetCount ?? titleCount;
    countSources[category] = assetCount !== null ? "资产区" : titleCount !== null ? "商品标题" : null;
    if (assetCount !== null && titleCount !== null && assetCount !== titleCount) {
      countConflicts.push({ 分类: category, 商品标题: titleCount, 资产区: assetCount });
    }
  }
  const skinNames = skinDetails.flatMap((group) => group.名称);
  const skinNamesFound = skinNames.length;
  const categories = new Set(skinDetails.map((group) => group.分类));
  const distinctNames = new Set(skinNames.map((name) => name.toLowerCase()));
  const namesComplete = skinCount !== null && skinNamesFound === skinCount && skinDetails.length > 0
    && categories.size === skinDetails.length && distinctNames.size === skinNamesFound
    && skinDetails.every((group) => group.分类总数 !== null && group.已拥有 !== null
      && group.名称.length === group.已拥有 && group.已拥有 <= group.分类总数);

  return {
    status: "ok",
    page,
    detail: {
      商品编号: displayedId,
      挂牌价格: price?.replaceAll(",", "") ?? null,
      区服: qq === wechat ? null : qq ? "qq" : "wechat",
      系统: android === ios ? null : android ? "android" : "ios",
      皮肤数量: skinCount,
      ...counts,
      英雄数量: labeledCount("英雄数量|英雄总数|英雄数|英雄"),
      贵族等级: labeledCount("贵族等级|贵族"),
      段位: rank,
      发布时间: published,
      皮肤明细: skinDetails.length ? skinDetails : null,
      已读取皮肤名称数: skinNamesFound,
      皮肤清单完整: namesComplete,
      分类数量来源: countSources,
      分类数量差异: countConflicts,
    },
    evidence: { url: sourceUrl, routeItemId, displayedId, title, skinTabActive },
  };
}
