const COLLECTION_ORIGIN = "https://www.pzds.com";
const COLLECTION_PERMISSION = { origins: [`${COLLECTION_ORIGIN}/*`] };
const COLLECTION_LIST_PATH = "/goodsList/7/6";
const COLLECTION_LIST_URL = `${COLLECTION_ORIGIN}${COLLECTION_LIST_PATH}`;
const COLLECTION_DETAIL_PATH = /^\/goodsDetails\/([A-Za-z0-9_-]{1,64})\/6\/?$/;
const COLLECTION_TIMEOUT_MS = 15_000;
const COLLECTION_POLL_MS = 300;
const COLLECTION_ACCESS_STOPS = new Set(["login_required", "verification_required", "access_restricted"]);

function newCollection(maxPages = 3, maxItems = 30) {
  const fullList = maxPages === null && maxItems === null;
  if (!fullList && (!Number.isInteger(maxPages) || maxPages < 1 || maxPages > 20 ||
      !Number.isInteger(maxItems) || maxItems < 1 || maxItems > 100)) return null;
  return {
    phase: "list", maxPages, maxItems, listRows: [], detailRows: [], pageSignatures: [],
    stopReason: null, failedItemId: null,
  };
}

function collectionProgress(collection) {
  return {
    phase: collection.phase,
    pages: collection.pageSignatures.length,
    items: collection.listRows.length,
    done: collection.detailRows.length,
    pending: collection.listRows.length - collection.detailRows.length,
    failedItemId: collection.failedItemId,
    stopReason: collection.stopReason,
  };
}

function checkedCollectionUrl(value) {
  const url = URL.parse(value);
  if (url?.origin !== COLLECTION_ORIGIN || url.username || url.password) return null;
  return url;
}

function listUrl(value) {
  const url = checkedCollectionUrl(value);
  if (url?.pathname.replace(/\/$/, "") !== COLLECTION_LIST_PATH ||
      Array.from(url.searchParams.keys()).some((key) => /token|password|cookie|credential|session/i.test(key))) return null;
  url.hash = "";
  return url.href;
}

function detailUrl(value, itemId) {
  const url = checkedCollectionUrl(value);
  return url && url.pathname.match(COLLECTION_DETAIL_PATH)?.[1] === itemId && !url.search && !url.hash ? url.href : null;
}

function nextCollectionItem(collection) {
  const completed = new Set(collection.detailRows.map((row) => row.商品编号));
  return collection.listRows.find((row) => !completed.has(row.商品编号));
}

async function stopCollection(task, reason) {
  const item = task.collection.phase === "details" && nextCollectionItem(task.collection);
  if (item && reason === "detail_failed") {
    task = { ...task, collection: { ...task.collection, failedItemId: item.商品编号 } };
  }
  return completeTask(task, "paused", reason);
}

function waitingForPage(task) {
  return Date.now() < task.pageDeadline;
}

function collectionPageFailure(task, reason = "page_unrecognized") {
  return stopCollection(task, task.collection.phase === "details" ? "detail_failed" : reason);
}

async function beginCollectionNavigation(task, targetUrl) {
  task = await saveTask({
    ...task, navigation: targetUrl, navigationStarted: task.trigger === "once",
    pageDeadline: Date.now() + COLLECTION_TIMEOUT_MS,
  });
  return launchCollectionNavigation(task);
}

async function launchCollectionNavigation(task) {
  const allowed = await ownedDocument(task);
  const tab = await getTab(task.tabId);
  const reason = collectionInterruption(task, tab);
  if (reason) return releaseTab(task, "paused", reason);
  if (!allowed || (task.pageUrl && tab.url !== task.pageUrl) || tab.pendingUrl || tab.status === "loading") {
    return releaseTab(task, "paused", "navigation_changed");
  }
  try {
    await chrome.tabs.update(task.tabId, { url: task.navigation });
  } catch {
    return collectionPageFailure(task);
  }
  return task.navigationStarted ? task : saveTask({ ...task, navigationStarted: true });
}

async function attachCollectionDocument(task, tab) {
  const current = tab.url;
  if (tab.pendingUrl && tab.pendingUrl !== task.navigation && tab.pendingUrl !== current) {
    return releaseTab(task, "paused", "navigation_changed");
  }
  if (current !== task.navigation) {
    if (current && current !== task.pageUrl && current !== previewUrl(task)) {
      const route = checkedCollectionUrl(current)?.pathname;
      const login = route && /(?:^|\/)(?:login|signin)(?:\/|$)/i.test(route);
      return releaseTab(task, "paused", login ? "login_required" : "navigation_changed");
    }
    // A worker can stop after persisting the destination but before dispatching it.
    if (task.navigationStarted === false && !tab.pendingUrl && tab.status === "complete" && waitingForPage(task)) {
      return launchCollectionNavigation(task);
    }
    return waitingForPage(task) ? task : collectionPageFailure(task, "page_timeout");
  }
  if (tab.status !== "complete") return waitingForPage(task) ? task : collectionPageFailure(task, "page_timeout");

  let documentId;
  try {
    const [injection] = await chrome.scripting.executeScript({
      target: { tabId: task.tabId }, world: "ISOLATED", files: ["live-reader.js", "collection-page.js"],
    });
    documentId = injection?.documentId;
  } catch {
    return task.trigger !== "once" && waitingForPage(task) ? task : collectionPageFailure(task);
  }
  const latestTab = await getTab(task.tabId);
  const reason = collectionInterruption(task, latestTab);
  if (reason) return releaseTab(task, "paused", reason);
  if (!documentId || latestTab.url !== task.navigation || latestTab.status !== "complete") {
    return releaseTab(task, "paused", "navigation_changed");
  }
  return saveTask({ ...task, pageUrl: current, documentId, navigation: null, navigationStarted: null });
}

async function callCollectionPage(task, action, signature = null, actionId = null) {
  const tab = await getTab(task.tabId);
  const reason = collectionInterruption(task, tab);
  if (reason) return { status: reason, relinquish: true };
  const inPageAdvance = task.step?.type === "advance" && listUrl(tab.url);
  if (tab.status === "loading" || (tab.url !== task.pageUrl && !inPageAdvance)) {
    return { status: "navigation_changed", relinquish: true };
  }
  try {
    const [injection] = await chrome.scripting.executeScript({
      target: { tabId: task.tabId, documentIds: [task.documentId] }, world: "ISOLATED",
      func: (command, baseline, id) => globalThis.panzhiCollectionPage(command, baseline, id),
      args: [action, signature, actionId],
    });
    return injection?.result ?? { status: "unrecognized_layout" };
  } catch {
    const permission = await chrome.permissions.contains(COLLECTION_PERMISSION);
    return { status: permission ? "navigation_changed" : "permission_required", relinquish: true };
  }
}

async function collectionReadStop(task, result) {
  if (result.status === "tab_visible") return releaseTab(task, "paused", "tab_selected");
  if (result.relinquish) return releaseTab(task, "paused", result.status);
  if (COLLECTION_ACCESS_STOPS.has(result.status)) return stopCollection(task, result.status);
  return null;
}

function saveListPage(collection, items, signature) {
  if (collection.pageSignatures.includes(signature)) return collection;
  const seen = new Set(collection.listRows.map((row) => row.商品编号));
  const listRows = [...collection.listRows];
  for (const row of items) {
    const id = row.商品编号;
    if (collection.maxItems !== null && listRows.length >= collection.maxItems) break;
    if (typeof id !== "string" || seen.has(id) || !detailUrl(row.商品链接, id)) continue;
    listRows.push(row);
    seen.add(id);
  }
  return { ...collection, listRows, pageSignatures: [...collection.pageSignatures, signature] };
}

async function advanceCollectionListing(task, signature) {
  const action = await callCollectionPage(task, "advance", signature, task.step.actionId);
  const stopped = await collectionReadStop(task, action);
  if (stopped) return stopped;
  return saveTask({ ...task, step: { ...task.step, dispatched: true } });
}

async function readCollectionList(task, result, tabUrl) {
  const { pagination } = result;
  if (task.trigger === "once" && tabUrl !== COLLECTION_LIST_URL) return collectionPageFailure(task);
  if (result.status !== "ok" || result.page !== "list" || !pagination?.signature || pagination.loading) {
    if (task.trigger === "once" && !pagination?.loading) return collectionPageFailure(task);
    return waitingForPage(task) ? task : collectionPageFailure(task, "page_timeout");
  }
  const signature = JSON.stringify([tabUrl, pagination.signature]);
  const ids = result.items.map((row) => row.商品编号);
  const terminalMarker = pagination.kind === "end" && ["empty", "marker"].includes(pagination.endSignal);
  if (task.step?.type === "advance") {
    const previousIds = task.step.itemIds;
    const changedCards = previousIds.length !== ids.length || ids.some((id, index) => id !== previousIds[index]);
    const movedToNextDocument = task.step.nextUrl === tabUrl && task.step.previousUrl !== tabUrl;
    if (!terminalMarker && (task.step.signature === signature || (!changedCards && !movedToNextDocument))) {
      if (task.step.signature === signature && task.step.actionId && !task.step.dispatched && waitingForPage(task)) {
        return advanceCollectionListing(task, pagination.signature);
      }
      return waitingForPage(task) ? task : collectionPageFailure(task, "page_timeout");
    }
  }
  if (task.visitedListPages.includes(signature) && !terminalMarker) return collectionPageFailure(task);

  const collection = saveListPage(task.collection, result.items, signature);
  const observation = { stage: "list", records: collection.listRows.slice(task.collection.listRows.length) };
  const atEnd = pagination.kind === "end";
  const captured = new Set(collection.listRows.map((row) => row.商品编号));
  const itemLimit = collection.maxItems !== null && collection.listRows.length >= collection.maxItems;
  const pageLimit = collection.maxPages !== null && collection.pageSignatures.length >= collection.maxPages;
  const trimmed = itemLimit && result.items.some((row) => !captured.has(row.商品编号));
  let stopReason = null;
  if (atEnd && !trimmed) stopReason = "list_end";
  else if (itemLimit) stopReason = "item_limit";
  else if (pageLimit) stopReason = "page_limit";

  if (stopReason) {
    return saveTask({
      ...task, collection: { ...collection, phase: "details", stopReason },
      pageUrl: tabUrl, step: null,
    }, observation);
  }

  const nextUrl = pagination.kind === "next_url" && listUrl(pagination.url);
  const canAdvance = nextUrl || ["next_button", "scroll"].includes(pagination.kind);
  if (!canAdvance) {
    if (collection !== task.collection || tabUrl !== task.pageUrl) {
      task = await saveTask({ ...task, collection, pageUrl: tabUrl }, observation);
    }
    return waitingForPage(task) ? task : collectionPageFailure(task);
  }
  task = await saveTask({
    ...task, collection, pageUrl: tabUrl, visitedListPages: [...task.visitedListPages, signature],
    listResumeUrl: nextUrl || task.listResumeUrl,
    step: {
      type: "advance", signature, itemIds: ids, nextUrl: nextUrl || null, previousUrl: tabUrl,
      actionId: nextUrl ? null : crypto.randomUUID(), dispatched: false,
    },
    pageDeadline: Date.now() + COLLECTION_TIMEOUT_MS,
  }, observation);
  if (nextUrl) return beginCollectionNavigation(task, nextUrl);
  return advanceCollectionListing(task, pagination.signature);
}

async function readCollectionDetail(task, result, item) {
  if (result.status !== "ok" || result.page !== "detail" || result.detail?.商品编号 !== item.商品编号) {
    return task.trigger !== "once" && waitingForPage(task) ? task : collectionPageFailure(task);
  }
  if (!task.step && result.skins === "available") {
    task = await saveTask({
      ...task, step: {
        type: "skins", until: Date.now() + COLLECTION_TIMEOUT_MS, actionId: crypto.randomUUID(), dispatched: false,
      },
    });
  }
  if (task.step?.type === "skins" && !result.detail.皮肤清单完整 && Date.now() < task.step.until) {
    if (task.step.actionId && !task.step.dispatched && result.skins === "available") {
      const action = await callCollectionPage(task, "skins", null, task.step.actionId);
      const stopped = await collectionReadStop(task, action);
      if (stopped) return stopped;
      return saveTask({ ...task, step: { ...task.step, dispatched: true } });
    }
    return task;
  }

  return saveTask({
    ...task, step: null,
    collection: {
      ...task.collection, failedItemId: null, detailRows: [...task.collection.detailRows, result.detail],
    },
  }, { stage: "detail", records: [result.detail] });
}

async function runCollectionStep(task) {
  const tab = await getTab(task.tabId);
  const reason = collectionInterruption(task, tab);
  if (reason) return releaseTab(task, "paused", reason);
  if (!await chrome.permissions.contains(COLLECTION_PERMISSION)) return releaseTab(task, "paused", "permission_required");
  if (task.navigation) return attachCollectionDocument(task, tab);

  const listing = task.collection.phase === "list";
  const item = listing ? null : nextCollectionItem(task.collection);
  if (!listing && !item) return completeTask(task);
  const target = listing
    ? (task.trigger !== "once" && listUrl(task.listResumeUrl)) || COLLECTION_LIST_URL
    : detailUrl(item.商品链接, item.商品编号);
  if (!target) return collectionPageFailure(task);
  if (!task.pageUrl || (!listing && task.pageUrl !== target)) return beginCollectionNavigation(task, target);
  const nextPage = listing && task.trigger !== "once" && listUrl(task.step?.nextUrl);
  if (nextPage && task.pageUrl === task.step.previousUrl) {
    return beginCollectionNavigation(task, nextPage);
  }

  const result = await callCollectionPage(task, "inspect");
  const stopped = await collectionReadStop(task, result);
  if (stopped) return stopped;
  const afterRead = await getTab(task.tabId);
  const afterReason = collectionInterruption(task, afterRead);
  if (afterReason) return releaseTab(task, "paused", afterReason);
  if (afterRead.url !== task.pageUrl && !(listing && task.step?.type === "advance" && listUrl(afterRead.url))) {
    return releaseTab(task, "paused", "navigation_changed");
  }
  return listing ? readCollectionList(task, result, afterRead.url) : readCollectionDetail(task, result, item);
}
