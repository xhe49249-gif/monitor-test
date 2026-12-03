// Injected alongside live-reader.js into the task tab's isolated world.
globalThis.panzhiCollectionPage = (() => {
  const siteOrigin = "https://www.pzds.com";
  const listPath = /^\/goodsList\/7\/6\/?$/;
  const detailPath = /^\/goodsDetails\/[A-Za-z0-9_-]{1,64}\/6\/?$/;
  const endText = /^[-—~～\s]*(?:已(?:经)?到底[了啦]?|到底[了啦]|(?:暂无|没有|已无)更多(?:商品|数据|内容)?[了啦]?|全部(?:商品)?(?:已)?加载完毕)[-—~～。！!\s]*$/;
  const restrictedText = /^(?:访问受限|访问被拒绝|拒绝访问|(?:请求|访问|操作)(?:过于)?频繁|请求过多|Forbidden|Too Many Requests|HTTP(?: ERROR)?\s+(?:403|429)|403 Forbidden|429 Too Many Requests)(?:[。！!，,：:\s].*)?$/i;
  const unauthorizedText = /^(?:HTTP(?: ERROR)?\s+401|401 Unauthorized|Unauthorized|请先登录|请重新登录|登录已过期)[。！!]?$/i;
  const verificationText = /^(?:访问验证|请完成安全验证|请按住滑块，拖动到最右边)[。！!]?$/;
  const paginatorSelector = ".el-pagination, .pagination, nav[aria-label*='分页'], [role='navigation'][aria-label*='分页']";
  let lastActionId = null;

  function rendered(element) {
    if (!element || element.closest("[hidden], script, style, template, noscript") || !element.getClientRects().length) return false;
    if (typeof element.checkVisibility === "function") {
      return element.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true, contentVisibilityAuto: true });
    }
    const style = getComputedStyle(element);
    return style.visibility === "visible" && style.opacity !== "0";
  }

  function normalize(value) {
    return (value ?? "").replace(/\s+/g, " ").trim();
  }

  function messageMatches(root, pattern) {
    if (!root) return false;
    const candidates = root.querySelectorAll("[role='status'], [role='alert'], dialog, p, div, span, h1, h2, h3");
    return [root, ...candidates].some((element) =>
      (!element.childElementCount || element.matches("[role='status'], [role='alert'], dialog"))
      && pattern.test(normalize(element.textContent)) && rendered(element));
  }

  function safeUrl(raw, path) {
    const url = raw ? URL.parse(raw, location.href) : null;
    if (url?.origin !== siteOrigin || url.username || url.password || !path.test(url.pathname)) return null;
    // Never carry credentials presented in an unexpected navigation link.
    if (Array.from(url.searchParams.keys()).some((key) => /token|password|cookie|credential|session/i.test(key))) return null;
    url.hash = "";
    return url;
  }

  function pageNumber(value) {
    const text = normalize(value);
    if (!/^[1-9]\d{0,5}$/.test(text)) return null;
    return Number(text);
  }

  function paginationPosition() {
    const selected = Array.from(document.querySelectorAll("[aria-current='page'], .el-pagination .el-pager .is-active, .el-pagination .el-pager .active"))
      .find((element) => element.closest(paginatorSelector) && rendered(element));
    const current = pageNumber(selected?.textContent);
    const container = selected?.closest(paginatorSelector);
    const lastNumber = container && Array.from(container.querySelectorAll(".el-pager li.number")).findLast(rendered);
    const last = pageNumber(container?.getAttribute("data-last-page")) ?? pageNumber(lastNumber?.textContent);
    return { current, last };
  }

  function controlLabel(element) {
    return normalize(element.getAttribute("aria-label")) || normalize(element.textContent) || normalize(element.getAttribute("title"));
  }

  function disabled(control) {
    return control.matches(":disabled, [aria-disabled='true'], .is-disabled, .disabled") || Boolean(control.closest("[inert]"));
  }

  function nextControl() {
    return Array.from(document.querySelectorAll("a[href], button, [role='button']")).find((element) =>
      (controlLabel(element) === "下一页" || element.matches(".el-pagination button.btn-next")) && rendered(element));
  }

  function inspectPagination(listing) {
    const { current, last } = paginationPosition();
    const items = listing.items ?? [];
    const signature = JSON.stringify([current, items.map((item) => item.商品编号)]);
    const loading = document.readyState === "loading" || Array.from(document.querySelectorAll(
      ".goods-list[aria-busy='true'], .goods-list [aria-busy='true'], .el-loading-mask, .el-pagination[aria-busy='true']",
    )).some(rendered);
    const position = { signature, currentPage: current, loading };
    if (listing.status !== "ok" || loading) return { kind: "waiting", ...position };
    if (listing.evidence?.empty) return { kind: "end", endSignal: "empty", ...position };
    if (messageMatches(document.body, endText)) return { kind: "end", endSignal: "marker", ...position };

    const next = nextControl();
    if (next) {
      if (disabled(next)) {
        return current && last && current === last
          ? { kind: "end", endSignal: "last_page", ...position }
          : { kind: "waiting", ...position };
      }
      const anchor = next.closest("a[href]");
      if (anchor) {
        const url = safeUrl(anchor.getAttribute("href"), listPath);
        const currentUrl = safeUrl(location.href, listPath);
        return url && url.href !== currentUrl?.href
          ? { kind: "next_url", url: url.href, ...position }
          : { kind: "unsupported", ...position };
      }
      if (next.matches("button, [role='button']") && next.closest(paginatorSelector)
          && !next.closest("form") && !next.hasAttribute("formaction")) {
        return { kind: "next_button", ...position };
      }
      return { kind: "unsupported", ...position };
    }
    return { kind: items.length ? "scroll" : "waiting", ...position };
  }

  function skinControl() {
    return Array.from(document.querySelectorAll(".filter-INDEX .name")).find((element) =>
      normalize(element.textContent) === "皮肤" && rendered(element) && !disabled(element)
      && !element.closest("a[href], form"));
  }

  function inspect() {
    if (document.visibilityState !== "hidden") return { status: "tab_visible", page: null };
    const result = readPanzhiPage();
    if (!result.page) return result;
    if (messageMatches(document.body, restrictedText)) return { status: "access_restricted", page: result.page };
    if (result.status === "verification_required" || result.status === "login_required") return result;
    if (messageMatches(document.body, verificationText)) return { status: "verification_required", page: result.page };
    if (messageMatches(document.body, unauthorizedText) || Array.from(document.querySelectorAll(".header-right-inner")).some((header) =>
      rendered(header) && Array.from(header.querySelectorAll("a, button, span, div")).some((element) =>
        normalize(element.textContent) === "登录/注册" && rendered(element)))) {
      return { status: "login_required", page: result.page };
    }
    if (result.page === "list") return { ...result, pagination: inspectPagination(result) };
    const skins = result.evidence?.skinTabActive ? "active" : skinControl() ? "available" : "unavailable";
    return { ...result, skins };
  }

  function scrollListing() {
    const links = Array.from(document.querySelectorAll(".goods-list a[href*='/goodsDetails/']"));
    const last = links.findLast((link) => rendered(link) && safeUrl(link.getAttribute("href"), detailPath));
    if (!last) return false;
    last.scrollIntoView({ block: "end", inline: "nearest", behavior: "instant" });
    return true;
  }

  return (action, expectedSignature, actionId) => {
    const result = inspect();
    if (action === "inspect" || result.status !== "ok") return result;
    if (document.visibilityState !== "hidden") return { status: "tab_visible", page: null };
    if (action === "skins" && result.page === "detail" && result.skins === "available") {
      if (actionId && lastActionId === actionId) return { ...result, performed: true };
      const control = skinControl();
      control?.click();
      if (control) lastActionId = actionId;
      return { ...result, performed: Boolean(control) };
    }
    if (action !== "advance" || result.page !== "list") return { ...result, performed: false };
    if (result.pagination.signature !== expectedSignature) return { ...result, status: "stale_page", performed: false };
    if (actionId && lastActionId === actionId) return { ...result, performed: true };
    let performed;
    if (result.pagination.kind === "next_button") {
      const control = nextControl();
      control?.click();
      performed = Boolean(control);
    } else {
      performed = result.pagination.kind === "scroll" && scrollListing();
    }
    if (performed) lastActionId = actionId;
    return { ...result, performed };
  };
})();
