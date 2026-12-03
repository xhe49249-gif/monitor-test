const readButton = document.querySelector("#read-button");
const statusElement = document.querySelector("#status");
const results = document.querySelector("#results");
const itemRows = document.querySelector("#item-rows");
const itemTable = itemRows.closest(".table-scroll");
const tableHeaders = itemTable.querySelector("thead tr");
const jsonPreview = document.querySelector("#json-preview");
const exportButton = document.querySelector("#export-button");

const unsupportedMessage = "请打开盼之王者荣耀商品列表或商品详情。";
const columns = ["商品编号", "商品标题", "挂牌价格"];

function setStatus(message, state = "") {
  statusElement.textContent = message;
  statusElement.dataset.state = state;
}

function clearResults() {
  results.hidden = true;
  if (exportButton.hasAttribute("href")) {
    URL.revokeObjectURL(exportButton.href);
    exportButton.removeAttribute("href");
  }
  itemRows.replaceChildren();
  jsonPreview.value = "";
}

function showJson(value, filename, label) {
  const json = JSON.stringify(value, null, 2);
  jsonPreview.value = json;
  exportButton.download = filename;
  exportButton.textContent = label;
  exportButton.href = URL.createObjectURL(new Blob([json], { type: "application/json;charset=utf-8" }));
  results.hidden = false;
}

function showTable(headers, rows) {
  tableHeaders.replaceChildren();
  for (const header of headers) {
    const cell = document.createElement("th");
    cell.scope = "col";
    cell.textContent = header;
    tableHeaders.append(cell);
  }
  for (const values of rows) {
    const row = itemRows.insertRow();
    for (const value of values) {
      row.insertCell().textContent = value ?? "—";
    }
  }
  itemTable.hidden = rows.length === 0;
}

function showResults({ items, duplicates, missingIds }, live = false) {
  showTable(columns, items.map((item) => columns.map((field) => item[field])));
  showJson(items, live ? "panzhi-b2-list.json" : "panzhi-b1-list.json", "导出 JSON");

  const messages = [items.length ? `已读取 ${items.length} 条商品。` : "当前列表为空。"];
  if (duplicates) messages.push(`已去除 ${duplicates} 条重复商品。`);
  if (missingIds) messages.push(`有 ${missingIds} 条未展示商品编号。`);
  setStatus(messages.join(" "));
}

function showDetail(detail) {
  const rows = Object.entries(detail).map(([field, value]) => {
    if (field === "皮肤明细" && Array.isArray(value)) {
      return [field, value.map((group) => `${group.分类} ${group.名称.length} 个`).join("、")];
    }
    return [field, typeof value === "object" && value !== null ? JSON.stringify(value) : value];
  });
  showTable(["字段", "读取值"], rows);
  showJson(detail, "panzhi-b2-detail.json", "导出 JSON");
  setStatus("已读取商品详情。");
}

async function readCurrentPage() {
  clearResults();
  readButton.disabled = true;
  setStatus("正在检查当前页面…");
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    const tabUrl = tab?.url ? URL.parse(tab.url) : null;
    const live = tabUrl?.origin === "https://www.pzds.com"
      && /^\/(?:goodsList\/7|goodsDetails\/[A-Za-z0-9_-]{1,64})\/6\/?$/.test(tabUrl.pathname);
    const fixture = tabUrl?.protocol === "http:" && tabUrl.hostname === "127.0.0.1";
    if (tab?.id === undefined || (!live && !fixture)) {
      setStatus(unsupportedMessage, "error");
      return;
    }

    const [injection] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      world: "ISOLATED",
      func: live ? readPanzhiPage : readPanzhiListings,
    });
    const output = injection?.result;
    if (output?.status === "ok" && Array.isArray(output.items)) {
      showResults(output, live);
    } else if (live && output?.status === "ok" && output.detail) {
      showDetail(output.detail);
    } else if (output?.status === "verification_required") {
      setStatus("盼之要求访问验证或限制了访问，已停止读取。", "error");
    } else if (output?.status === "login_required") {
      setStatus("页面要求登录，已停止读取。", "error");
    } else if (output?.status === "unsupported_page") {
      setStatus(unsupportedMessage, "error");
    } else {
      setStatus("页面结构异常，无法确认商品内容。", "error");
    }
  } catch {
    setStatus("当前页读取失败。", "error");
  } finally {
    readButton.disabled = false;
  }
}

readButton.addEventListener("click", readCurrentPage);
readCurrentPage();

const backgroundStatus = document.querySelector("#background-status");
const backgroundProgress = document.querySelector("#background-progress");
const backgroundReference = document.querySelector("#background-task-reference");
const backgroundId = document.querySelector("#background-task-id");
const backgroundError = document.querySelector("#background-error");
const backgroundForm = document.querySelector("#background-controls");
const backgroundRange = document.querySelector("#background-range");
const backgroundFullList = document.querySelector("#background-full-list");
const backgroundLimits = document.querySelector("#background-limits");
const backgroundMaxPages = document.querySelector("#background-max-pages");
const backgroundMaxItems = document.querySelector("#background-max-items");
const backgroundCollect = document.querySelector("#background-collect");
const backgroundOnce = document.querySelector("#background-once");
const backgroundStart = document.querySelector("#background-start");
const backgroundPause = document.querySelector("#background-pause");
const backgroundResume = document.querySelector("#background-resume");
const backgroundFinish = document.querySelector("#background-finish");
const backgroundExport = document.querySelector("#background-export");
const backgroundExportLinks = document.querySelector("#background-export-links");
const backgroundButtons = [backgroundCollect, backgroundOnce, backgroundStart, backgroundPause, backgroundResume, backgroundFinish, backgroundExport];
const backgroundSite = { origins: ["https://www.pzds.com/*"] };
const pauseMessages = {
  tab_selected: "任务标签被选中，已交给你操作。",
  tab_taken_over: "任务标签已被接管。",
  tab_closed: "任务标签已关闭。",
  browser_restarted: "Chrome 或扩展已重新启动。",
  tab_unavailable: "任务标签不可用。",
  interrupted: "任务已中断。",
  storage_limit: "扩展本地存储已满，已保留上次保存的读取进度。",
  permission_required: "请允许扩展访问盼之，再恢复任务。",
  login_required: "请在方便时自行登录盼之，再恢复任务。",
  verification_required: "盼之要求验证。处理后可手动恢复。",
  access_restricted: "盼之限制了访问。处理后可手动恢复。",
  page_unrecognized: "页面结构无法确认。",
  page_timeout: "等待页面更新超时。",
  detail_failed: "当前商品详情读取失败，已保留待处理记录。",
  navigation_changed: "任务标签离开了预期的商品页面。",
  user_paused: "已保留读取进度。",
  once_authorization_lost: "单次提交授权已结束，已保留本地记录。",
  once_ingest_failed: "单次提交失败，未确认的记录保留在队列中。",
  ingest_permission_required: "本机 FastAPI 权限已失效。",
};
const taskErrors = {
  task_busy: "已有任务，请先结束或恢复该任务。",
  task_changed: "任务已变化，请按当前状态操作。",
  no_window: "没有可用的普通 Chrome 窗口。",
  invalid_limits: "页数应为 1 至 20，商品数应为 1 至 100。",
  permission_required: "请允许扩展访问盼之后再试。",
  monitor_resume_required: "请在「定时监控」中恢复这轮任务。",
  once_ingest_not_ready: "请核对本机连接并保持自动提交暂停。",
  once_queue_pending: "待提交队列必须为空才能开始单次采集。",
  once_monitor_active: "请先关闭定时监控。",
  once_resume_forbidden: "单次任务已停止，需要重新验收后再发起新的任务。",
  ingest_permission_check_failed: "查询本机 FastAPI 权限时发生异常。",
  ingest_permission_required: "请检查扩展的本机 FastAPI 权限。",
  ingest_timeout_setup_failed: "无法初始化本机连接的超时控制。",
  ingest_unreachable: "本机 FastAPI 暂时不可达。",
  ingest_unauthorized: "本机 FastAPI 拒绝了专用令牌。",
  ingest_database_mismatch: "本机 FastAPI 数据库标识不匹配。",
  ingest_service_read_only: "本机 FastAPI 当前不可写。",
  ingest_rejected: "本机连接接口返回了预期之外的响应。",
  worker_error: "无法操作后台任务，请重试。",
};
const backgroundFailureTitles = Object.freeze({
  permission_request_failed: "权限申请失败",
  message_send_failed: "消息发送失败",
  worker_no_response: "Worker 未响应",
  connection_verification_failed: "连接验证失败",
  once_authorization_failed: "单次授权失败",
  task_creation_failed: "后台任务创建失败",
  worker_message_failed: "Worker 消息处理失败",
});
const backgroundFailureCategories = Object.freeze({
  permission_required: "permission_request_failed",
  once_ingest_not_ready: "once_authorization_failed",
  once_queue_pending: "once_authorization_failed",
  once_monitor_active: "once_authorization_failed",
  once_resume_forbidden: "once_authorization_failed",
  ingest_permission_check_failed: "connection_verification_failed",
  ingest_permission_required: "connection_verification_failed",
  ingest_timeout_setup_failed: "connection_verification_failed",
  ingest_unreachable: "connection_verification_failed",
  ingest_unauthorized: "connection_verification_failed",
  ingest_database_mismatch: "connection_verification_failed",
  ingest_service_read_only: "connection_verification_failed",
  ingest_rejected: "connection_verification_failed",
  no_window: "task_creation_failed",
  worker_error: "worker_message_failed",
});
const backgroundDiagnosticActions = new Set(["status", "start", "start-once", "resume", "pause", "finish", "export"]);
const popupErrorTypes = new Set(["Error", "TypeError", "NotAllowedError", "AbortError", "TimeoutError", "InvalidStateError"]);
const listStopMessages = {
  list_end: "已到达列表末尾。",
  page_limit: "已达到页数上限。",
  item_limit: "已达到商品数上限。",
};

let backgroundTask;
let backgroundRevision = 0;
let backgroundRequestPending = false;

function renderBackgroundTask() {
  const state = backgroundTask?.state;
  const collection = backgroundTask?.mode === "collection";
  const scheduled = backgroundTask?.trigger === "monitor";
  const oneShot = backgroundTask?.trigger === "once";
  const progress = backgroundTask?.progress;
  const canStart = backgroundTask !== undefined && (!state || state === "completed");
  const target = progress?.phase === "details" ? "详情" : "商品列表";
  const readingMessage = scheduled ? `定时监控正在后台读取${target}…` : `正在后台读取${target}…`;
  const messages = {
    opening: "正在创建后台标签…",
    running: collection ? readingMessage : "模拟标签在后台运行。",
    paused: oneShot ? `单次任务已停止。${onceStopMessage(backgroundTask?.reason)}` : `已暂停。${pauseMessages[backgroundTask?.reason] ?? ""}`,
    closing: "正在结束任务…",
    completed: oneShot ? "单次采集与提交已结束。" : collection ? "读取任务已结束。" : "任务已结束。",
  };
  backgroundStatus.textContent = messages[state] ?? (backgroundTask === null ? "暂无任务。" : "任务状态未知。");
  backgroundProgress.hidden = !progress;
  if (progress) {
    const counts = `列表 ${progress.pages} 页，商品 ${progress.items} 件，已读详情 ${progress.done} 件，待处理 ${progress.pending} 件。`;
    const end = listStopMessages[progress.stopReason] ?? "";
    const failure = progress.failedItemId ? `${oneShot ? "读取未完成的商品" : "待重试商品"} ${progress.failedItemId}。` : "";
    backgroundProgress.textContent = counts + end + failure;
  }
  backgroundReference.hidden = !backgroundTask?.id;
  backgroundId.textContent = backgroundTask?.id ?? "";
  backgroundRange.hidden = !canStart;
  backgroundLimits.hidden = !canStart || backgroundFullList.checked;
  backgroundMaxPages.disabled = backgroundMaxItems.disabled = backgroundLimits.hidden;
  backgroundCollect.hidden = !canStart;
  backgroundOnce.hidden = !canStart;
  backgroundStart.hidden = !canStart;
  backgroundPause.hidden = !collection || state !== "running";
  backgroundResume.hidden = state !== "paused" || scheduled || oneShot;
  backgroundFinish.hidden = state !== "running" && state !== "paused";
  backgroundExport.hidden = !progress || !["paused", "completed"].includes(state) ||
    (state === "paused" && progress.items === 0);
  for (const button of backgroundButtons) button.disabled = backgroundRequestPending;
}

function onceStopMessage(reason) {
  if (reason === "login_required") return "站点要求登录。";
  if (reason === "verification_required") return "站点要求验证。";
  if (reason === "access_restricted") return "站点限制了访问。";
  return pauseMessages[reason] ?? "";
}

function clearBackgroundExport() {
  for (const link of backgroundExportLinks.querySelectorAll("a")) URL.revokeObjectURL(link.href);
  backgroundExportLinks.replaceChildren();
  backgroundExportLinks.hidden = true;
}

function updateBackgroundTask(task) {
  if (backgroundTask?.id !== task?.id || backgroundTask?.progress?.items !== task?.progress?.items ||
      backgroundTask?.progress?.done !== task?.progress?.done) clearBackgroundExport();
  backgroundTask = task && {
    id: task.id, mode: task.mode, trigger: task.trigger, state: task.state, reason: task.reason, progress: task.progress,
  };
}

function exportBackgroundRows(rows, taskId) {
  const maxBytes = 2_000_000;
  const maxRows = 1_000;
  const encoder = new TextEncoder();
  const files = [];
  let batch = [];
  let bytes = 2;
  for (const row of rows) {
    const json = JSON.stringify(row);
    const size = encoder.encode(json).byteLength;
    if (size + 2 > maxBytes) return false;
    if (batch.length === maxRows || bytes + size + Number(batch.length > 0) > maxBytes) {
      files.push(batch);
      batch = [];
      bytes = 2;
    }
    bytes += size + Number(batch.length > 0);
    batch.push(json);
  }
  files.push(batch);
  clearBackgroundExport();
  for (const [index, file] of files.entries()) {
    const link = document.createElement("a");
    const suffix = files.length > 1 ? `-${index + 1}` : "";
    link.download = `panzhi-${taskId}${suffix}.json`;
    link.textContent = files.length > 1 ? `下载第 ${index + 1} 份` : "下载 JSON";
    link.href = URL.createObjectURL(new Blob([`[${file.join(",")}]`], { type: "application/json;charset=utf-8" }));
    backgroundExportLinks.append(link);
  }
  backgroundExportLinks.hidden = false;
  if (files.length === 1) backgroundExportLinks.firstElementChild.click();
  return true;
}

function showBackgroundFailure(category, detail = "", httpStatus = null) {
  const title = Object.hasOwn(backgroundFailureTitles, category) ? `${backgroundFailureTitles[category]}。` : "";
  const status = Number.isInteger(httpStatus) && httpStatus >= 100 && httpStatus <= 599 ? `HTTP ${httpStatus}。` : "";
  backgroundError.textContent = title + status + detail || "后台任务未能完成。";
  backgroundError.hidden = false;
}

function showWorkerFailure(response) {
  const diagnostic = response.diagnostic;
  const code = diagnostic?.code ?? response.error;
  let category = diagnostic?.category;
  if (!Object.hasOwn(backgroundFailureTitles, category)) {
    category = Object.hasOwn(backgroundFailureCategories, code) ? backgroundFailureCategories[code] : null;
  }
  const detail = code !== "worker_error" && Object.hasOwn(taskErrors, code) ? taskErrors[code] : "";
  showBackgroundFailure(category, detail, diagnostic?.httpStatus);
}

function popupRequestFailure(phase, error) {
  if (phase === "permission_request") return "permission_request_failed";
  if (phase === "message_send") {
    const message = typeof error?.message === "string" ? error.message : "";
    return /\bmessage (?:port|channel) closed before (?:a )?response was received\b/i.test(message)
      ? "worker_no_response" : "message_send_failed";
  }
  return "worker_message_failed";
}

function recordPopupFailure(action, phase, category, type) {
  console.warn("后台任务诊断", { action: backgroundDiagnosticActions.has(action) ? action : "unknown",
    phase, category, type, message: backgroundFailureTitles[category] });
}

async function requestBackgroundTask(action, fields = {}) {
  if (backgroundRequestPending) return;
  const revision = backgroundRevision;
  backgroundRequestPending = true;
  backgroundError.hidden = true;
  for (const button of backgroundButtons) button.disabled = true;
  let phase = "permission_request";
  try {
    const needsPermission = action === "start-once" || fields.mode === "collection" ||
      (action === "resume" && backgroundTask?.mode === "collection");
    if (needsPermission && !await chrome.permissions.request(backgroundSite)) {
      recordPopupFailure(action, phase, "permission_request_failed", "PermissionDenied");
      showBackgroundFailure("permission_request_failed", taskErrors.permission_required);
      return;
    }
    phase = "message_send";
    const response = await chrome.runtime.sendMessage({
      type: `background-task:${action}`,
      taskId: backgroundTask?.id,
      ...fields,
    });
    phase = "message_response";
    if (typeof response?.ok !== "boolean") {
      recordPopupFailure(action, phase, "worker_no_response", "InvalidResponse");
      showBackgroundFailure("worker_no_response");
      return;
    }
    const taskReturned = response.ok || response.error === "task_busy" || response.error === "task_changed";
    if (revision === backgroundRevision && taskReturned) updateBackgroundTask(response.task);
    if (!response.ok || response.diagnostic?.category === "task_creation_failed") {
      showWorkerFailure(response);
    } else if (action === "export" && !exportBackgroundRows(response.rows, response.task.id)) {
      backgroundError.textContent = "单条记录超过导入大小上限，无法生成导入文件。";
      backgroundError.hidden = false;
    }
  } catch (error) {
    const category = popupRequestFailure(phase, error);
    const type = popupErrorTypes.has(error?.name) ? error.name : "Error";
    recordPopupFailure(action, phase, category, type);
    showBackgroundFailure(category);
  } finally {
    backgroundRequestPending = false;
    renderBackgroundTask();
  }
}

chrome.storage.onChanged.addListener((changes, area) => {
  if (area !== "local" || !changes.backgroundTabTask) return;
  backgroundRevision += 1;
  updateBackgroundTask(changes.backgroundTabTask.newValue ?? null);
  renderBackgroundTask();
});
backgroundForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const fullList = backgroundFullList.checked;
  requestBackgroundTask("start", {
    mode: "collection",
    maxPages: fullList ? null : backgroundMaxPages.valueAsNumber,
    maxItems: fullList ? null : backgroundMaxItems.valueAsNumber,
  });
});
backgroundFullList.addEventListener("change", renderBackgroundTask);
backgroundOnce.addEventListener("click", () => requestBackgroundTask("start-once"));
backgroundStart.addEventListener("click", () => requestBackgroundTask("start"));
backgroundPause.addEventListener("click", () => requestBackgroundTask("pause"));
backgroundResume.addEventListener("click", () => requestBackgroundTask("resume"));
backgroundFinish.addEventListener("click", () => requestBackgroundTask("finish"));
backgroundExport.addEventListener("click", () => requestBackgroundTask("export"));
requestBackgroundTask("status");

const monitorStatus = document.querySelector("#monitor-status");
const monitorTiming = document.querySelector("#monitor-timing");
const monitorError = document.querySelector("#monitor-error");
const monitorForm = document.querySelector("#monitor-controls");
const monitorInterval = document.querySelector("#monitor-interval");
const monitorFullList = document.querySelector("#monitor-full-list");
const monitorSizeLimits = document.querySelector("#monitor-size-limits");
const monitorMaxPages = document.querySelector("#monitor-max-pages");
const monitorMaxItems = document.querySelector("#monitor-max-items");
const monitorEnable = document.querySelector("#monitor-enable");
const monitorPause = document.querySelector("#monitor-pause");
const monitorResume = document.querySelector("#monitor-resume");
const monitorDisable = document.querySelector("#monitor-disable");
const monitorButtons = [monitorEnable, monitorPause, monitorResume, monitorDisable];
const monitorFormatter = new Intl.DateTimeFormat("zh-CN", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
const monitorErrors = {
  ...taskErrors,
  invalid_limits: "间隔应为 1 至 1440 分钟，页数应为 1 至 20，商品数应为 1 至 100。",
  task_busy: "请先结束或恢复已暂停的手动任务，再恢复定时。",
  ingest_config_required: "请先配置本机 FastAPI，定时结果才能进入待提交队列。",
  monitor_state_changed: "定时状态已变化，请按当前状态操作。",
  worker_error: "无法更新定时监控，请重试。",
};
const monitorSkipMessages = {
  task_busy: "上次触发遇到已有任务，已跳过。",
  no_window: "上次触发没有可用的普通 Chrome 窗口，已跳过。",
};
const monitorPauseMessages = {
  ...pauseMessages,
  alarm_unavailable: "Chrome 闹钟暂不可用。可手动恢复以重新安排。",
  ingest_config_required: monitorErrors.ingest_config_required,
  no_window: "没有可用的普通 Chrome 窗口。打开窗口后可手动恢复。",
  monitor_error: "定时任务未能启动。可手动恢复。",
};
let monitor;
let monitorRequestPending = false;
let monitorRefreshQueued = false;

function renderMonitor() {
  const state = monitor?.state;
  const pauseMessage = monitor?.reason === "user_paused" ? "" : monitorPauseMessages[monitor?.reason] ?? "";
  const statuses = {
    disabled: "已关闭。",
    enabled: "已启用。",
    paused: `已暂停。${pauseMessage}`,
  };
  monitorStatus.textContent = statuses[state] ?? "正在检查定时状态…";

  const times = [];
  if (state === "enabled") {
    if (!Number.isFinite(monitor?.nextRunAt)) {
      times.push("当前没有可执行的 Chrome 闹钟。");
    } else if (monitor.nextRunAt > Date.now()) {
      times.push(`下次预计 ${monitorFormatter.format(monitor.nextRunAt)}。`);
    } else {
      times.push("已到预计时间，等待 Chrome 调度。");
    }
  }
  if (Number.isFinite(monitor?.lastDelayedAt)) {
    times.push(`原定 ${monitorFormatter.format(monitor.lastDelayedAt)} 的定时触发未按时执行。`);
  }
  if (Number.isFinite(monitor?.lastFinishedAt) && monitor.lastFinishedAt > 0) {
    times.push(`上一轮结束于 ${monitorFormatter.format(monitor.lastFinishedAt)}。`);
  } else if (Number.isFinite(monitor?.lastRunAt) && monitor.lastRunAt > 0) {
    times.push(`最近一轮开始于 ${monitorFormatter.format(monitor.lastRunAt)}。`);
  }
  if (monitorSkipMessages[monitor?.lastSkipReason]) times.push(monitorSkipMessages[monitor.lastSkipReason]);
  monitorTiming.textContent = times.join(" ");
  monitorTiming.hidden = times.length === 0;

  monitorEnable.hidden = state !== "disabled";
  monitorPause.hidden = state !== "enabled";
  monitorResume.hidden = state !== "paused";
  monitorDisable.hidden = state !== "enabled" && state !== "paused";
  const settingsLocked = monitorRequestPending || state !== "disabled";
  monitorInterval.disabled = monitorFullList.disabled = settingsLocked;
  monitorSizeLimits.hidden = monitorFullList.checked;
  monitorMaxPages.disabled = monitorMaxItems.disabled = settingsLocked || monitorFullList.checked;
  for (const button of monitorButtons) button.disabled = monitorRequestPending;
}

function updateMonitor(next) {
  for (const [key, input] of [["intervalMinutes", monitorInterval], ["maxPages", monitorMaxPages], ["maxItems", monitorMaxItems]]) {
    if (next[key] !== monitor?.[key] && Number.isInteger(next[key])) input.value = String(next[key]);
  }
  if (next.maxPages !== monitor?.maxPages || next.maxItems !== monitor?.maxItems) {
    monitorFullList.checked = next.maxPages === null && next.maxItems === null;
  }
  monitor = next;
}

async function requestMonitor(action, fields = {}) {
  if (monitorRequestPending) {
    if (action === "status") monitorRefreshQueued = true;
    return;
  }
  monitorRequestPending = true;
  if (action !== "status") monitorError.hidden = true;
  renderMonitor();
  try {
    const needsPermission = action === "enable" || action === "resume";
    if (needsPermission && !await chrome.permissions.request(backgroundSite)) {
      monitorError.textContent = monitorErrors.permission_required;
      monitorError.hidden = false;
      return;
    }
    const response = await chrome.runtime.sendMessage({ type: `background-task:monitor-${action}`, ...fields });
    if (response?.monitor) updateMonitor(response.monitor);
    if (!response?.ok) {
      monitorError.textContent = monitorErrors[response?.error] ?? monitorErrors.worker_error;
      monitorError.hidden = false;
    }
  } catch {
    monitorError.textContent = monitorErrors.worker_error;
    monitorError.hidden = false;
  } finally {
    monitorRequestPending = false;
    renderMonitor();
    if (monitorRefreshQueued) {
      monitorRefreshQueued = false;
      requestMonitor("status");
    }
  }
}

chrome.storage.onChanged.addListener((changes, area) => {
  if (area === "local" && changes.backgroundMonitor) requestMonitor("status");
});
monitorForm.addEventListener("submit", (event) => {
  event.preventDefault();
  requestMonitor("enable", {
    intervalMinutes: monitorInterval.valueAsNumber,
    maxPages: monitorFullList.checked ? null : monitorMaxPages.valueAsNumber,
    maxItems: monitorFullList.checked ? null : monitorMaxItems.valueAsNumber,
  });
});
monitorFullList.addEventListener("change", renderMonitor);
monitorPause.addEventListener("click", () => requestMonitor("pause"));
monitorResume.addEventListener("click", () => requestMonitor("resume"));
monitorDisable.addEventListener("click", () => requestMonitor("disable"));
requestMonitor("status");

const ingestStatusElement = document.querySelector("#ingest-status");
const ingestFeedbackElement = document.querySelector("#ingest-feedback");
const ingestErrorElement = document.querySelector("#ingest-error");
const ingestForm = document.querySelector("#ingest-controls");
const ingestPortInput = document.querySelector("#ingest-port");
const ingestDatabaseInput = document.querySelector("#ingest-database-id");
const ingestTokenInput = document.querySelector("#ingest-token");
const ingestSaveButton = document.querySelector("#ingest-save");
const ingestEnableButton = document.querySelector("#ingest-enable");
const ingestRetryButton = document.querySelector("#ingest-retry");
const ingestPauseButton = document.querySelector("#ingest-pause");
const ingestMessages = {
  ingest_unreachable: "本机服务暂不可达，请检查 FastAPI 是否已启动。",
  ingest_unauthorized: "本机服务拒绝了令牌。请核对并重新保存。",
  ingest_rejected: "本机服务拒绝了队列中的记录。记录已保留。",
  ingest_unconfirmed: "未收到本机服务的入库确认。记录已保留。",
  ingest_destination_changed: "已有待提交记录，请使用原端口和数据库 ID。",
  ingest_permission_required: "请允许扩展访问本机 FastAPI。",
  ingest_invalid_config: "请填写有效端口、数据库 ID 和专用入库令牌。",
  ingest_database_mismatch: "实际数据库 ID 与配置不符，待提交记录已保留。",
  ingest_service_read_only: "本机服务处于只读检查模式或数据库未就绪。",
  ingest_pause_required: "请暂停自动提交后再更新连接。",
  worker_error: "无法更新自动提交设置，请重试。",
};
let ingest;
let ingestRequestPending = false;
let ingestRefreshQueued = false;

function renderIngest() {
  const settingsDisabled = !ingest || ingest.enabled || ingestRequestPending;
  ingestSaveButton.disabled = settingsDisabled;
  ingestPortInput.disabled = ingestDatabaseInput.disabled = ingestTokenInput.disabled = settingsDisabled;
  ingestTokenInput.required = !ingest?.configured;
  ingestEnableButton.hidden = !ingest?.configured || ingest.enabled;
  ingestRetryButton.hidden = !ingest?.enabled || !ingest.pending;
  ingestPauseButton.hidden = !ingest?.enabled;
  ingestEnableButton.disabled = ingestRetryButton.disabled = ingestPauseButton.disabled = ingestRequestPending;
  if (!ingest) return;
  const state = ingest.enabled ? `已启用，本机端口 ${ingest.port}。`
    : ingest.configured ? `自动提交已暂停，本机端口 ${ingest.port}。` : "尚未配置本机连接。";
  ingestStatusElement.textContent = `${state}待提交 ${ingest.pending} 条。${ingestMessages[ingest.error] ?? ""}`;
}

async function requestIngest(action, fields = {}) {
  if (ingestRequestPending) {
    if (action === "status") ingestRefreshQueued = true;
    return;
  }
  ingestRequestPending = true;
  if (action !== "status") ingestErrorElement.hidden = ingestFeedbackElement.hidden = true;
  renderIngest();
  try {
    if (["configure", "enable", "retry"].includes(action)) {
      const port = action === "configure" ? fields.port : ingest.port;
      if (!await chrome.permissions.request({ origins: [`http://127.0.0.1:${port}/*`] })) {
        ingestErrorElement.textContent = ingestMessages.ingest_permission_required;
        ingestErrorElement.hidden = false;
        return;
      }
    }
    const response = await chrome.runtime.sendMessage({ type: `background-task:ingest-${action}`, ...fields });
    if (response?.ingest) {
      if (response.ingest.port !== ingest?.port) ingestPortInput.value = String(response.ingest.port);
      if (response.ingest.databaseId !== ingest?.databaseId) ingestDatabaseInput.value = response.ingest.databaseId ?? "";
      ingest = response.ingest;
    }
    if (!response?.ok) {
      ingestErrorElement.textContent = ingestMessages[response?.error] ?? ingestMessages.worker_error;
      ingestErrorElement.hidden = false;
    } else if (action === "configure") {
      ingestTokenInput.value = "";
      ingestFeedbackElement.textContent = "健康检查、数据库标识和令牌均已验证，自动提交仍处于暂停状态。";
      ingestFeedbackElement.hidden = false;
    }
  } catch {
    ingestErrorElement.textContent = ingestMessages.worker_error;
    ingestErrorElement.hidden = false;
  } finally {
    ingestRequestPending = false;
    renderIngest();
    if (ingestRefreshQueued) {
      ingestRefreshQueued = false;
      requestIngest("status");
    }
  }
}

chrome.storage.onChanged.addListener((changes, area) => {
  if (area === "local" && (changes.panzhiIngestConfig || changes.panzhiIngestOutbox)) requestIngest("status");
});
ingestForm.addEventListener("submit", (event) => {
  event.preventDefault();
  requestIngest("configure", {
    port: ingestPortInput.valueAsNumber,
    databaseId: ingestDatabaseInput.value.trim().toLowerCase(),
    token: ingestTokenInput.value,
  });
});
ingestEnableButton.addEventListener("click", () => requestIngest("enable"));
ingestRetryButton.addEventListener("click", () => requestIngest("retry"));
ingestPauseButton.addEventListener("click", () => requestIngest("pause"));
requestIngest("status");
