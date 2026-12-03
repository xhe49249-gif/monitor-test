importScripts("collection-task.js", "monitor-task.js", "ingest-task.js");

const TASK_KEY = "backgroundTabTask";
const SESSION_KEY = "backgroundTabSession";
const MESSAGE_PREFIX = "background-task:";
const POPUP_URL = chrome.runtime.getURL("popup.html");
const PREVIEW_URL = chrome.runtime.getURL("task-preview.html");
const OPEN_TIMEOUT_MS = 15_000;
let pendingOperation = Promise.resolve();
let closing = null;
let collectionAction = null;
let collectionTimer = null;

class OnceIngestFailure extends Error {}

class WorkerDiagnosticFailure extends Error {
  constructor(diagnostic) {
    super(diagnostic.message);
    this.diagnostic = diagnostic;
  }
}

const DIAGNOSTIC_ACTIONS = new Set([
  "status", "start", "start-once", "resume", "pause", "finish", "export", "preview-ready",
  "monitor-status", "monitor-enable", "monitor-pause", "monitor-resume", "monitor-disable",
  "ingest-status", "ingest-configure", "ingest-pause", "ingest-enable", "ingest-retry",
]);
const DIAGNOSTIC_ERROR_NAMES = new Set([
  "Error", "TypeError", "ReferenceError", "RangeError", "SyntaxError", "DOMException",
  "AbortError", "TimeoutError", "NotAllowedError", "InvalidStateError", "SecurityError",
  "NetworkError", "QuotaExceededError", "InvalidAccessError",
]);
const DIAGNOSTIC_CODES = new Set([
  "task_busy", "no_window", "permission_required", "tab_unavailable", "tab_selected",
  "worker_error", "once_ingest_not_ready", "once_queue_pending", "once_monitor_active",
  "ingest_permission_required", "ingest_permission_check_failed", "ingest_database_mismatch",
  "ingest_service_read_only", "ingest_unauthorized", "ingest_unreachable", "ingest_rejected", "ingest_timeout_setup_failed",
]);
const DIAGNOSTIC_MESSAGES = {
  message_dispatch: "后台无法处理扩展消息。",
  message_response: "后台无法发送扩展消息回包。",
  task_status_read: "无法读取后台任务状态。",
  task_reconcile: "无法核对后台任务状态。",
  monitor_request: "后台无法处理定时监控请求。",
  ingest_request: "后台无法处理提交设置请求。",
  once_permission_check: "无法确认盼之访问权限。",
  once_authorization: "单次采集准入未通过。",
  local_permission: "检查本机 FastAPI 访问权限。",
  connection_setup: "无法初始化本机连接的超时控制。",
  health: "检查本机 FastAPI 健康接口。",
  database: "核对正式数据库标识和运行状态。",
  connection: "核对本机 FastAPI 连接和凭据。",
  task_window_check: "未能确认可用的普通 Chrome 窗口。",
  task_session: "未能初始化后台任务会话。",
  task_opening_write: "未能保存后台任务的启动状态。",
  task_tab_create: "未能创建可用的后台任务标签。",
  task_tab_save: "未能保存后台任务标签状态。",
  collection_step: "后台商品读取已中断。",
  tab_event: "无法更新后台任务标签状态。",
  collection_permission_removed: "无法更新后台读取的权限状态。",
};
const DIAGNOSTIC_CODE_MESSAGES = new Map([
  ["ingest_permission_check_failed", "本机 FastAPI 权限查询发生异常。"],
  ["ingest_permission_required", "尚未授予本机 FastAPI 访问权限。"],
]);
const INGEST_DIAGNOSTIC_PHASES = new Set([
  "once_authorization", "local_permission", "connection_setup", "health", "database", "connection",
]);
const INGEST_DIAGNOSTIC_TYPES = new Set([
  "permission_result", "request_issued", "http_response", "database_check", "rejected", "exception",
]);

function buildWorkerDiagnostic(action, category, phase, options = {}) {
  const { error, code, type, httpStatus } = options;
  const diagnostic = {
    action, category, phase,
    type: type ?? (DIAGNOSTIC_ERROR_NAMES.has(error?.name) ? error.name : "UnknownError"),
    message: DIAGNOSTIC_CODE_MESSAGES.get(code) ?? DIAGNOSTIC_MESSAGES[phase],
  };
  if (DIAGNOSTIC_CODES.has(code)) diagnostic.code = code;
  if (Number.isInteger(httpStatus) && httpStatus >= 100 && httpStatus <= 599) diagnostic.httpStatus = httpStatus;
  for (const field of ["permissionCheckSucceeded", "permitted", "databaseMatches"]) {
    if (typeof options[field] === "boolean") diagnostic[field] = options[field];
  }
  return diagnostic;
}

function onceIngestDiagnostic(event) {
  if (!INGEST_DIAGNOSTIC_PHASES.has(event?.phase) ||
      (!INGEST_DIAGNOSTIC_TYPES.has(event.type) && !DIAGNOSTIC_ERROR_NAMES.has(event.type) && event.type !== "UnknownError")) return null;
  const category = event.phase === "once_authorization" ? "once_authorization_failed"
    : DIAGNOSTIC_CODES.has(event.code) ? "connection_verification_failed" : "connection_verification";
  const diagnostic = buildWorkerDiagnostic("start-once", category, event.phase, event);
  if (event.type === "request_issued") {
    if (event.phase === "health") diagnostic.message = "发起本机 GET /health 请求。";
    if (event.phase === "connection") diagnostic.message = "发起本机 GET /api/collectors/panzhi/connection 请求。";
  }
  return diagnostic;
}

function serialize(operation) {
  const result = pendingOperation.then(operation);
  pendingOperation = result.catch(() => {});
  return result;
}

async function readTask() {
  return (await chrome.storage.local.get(TASK_KEY))[TASK_KEY] ?? null;
}

async function saveTask(task, observation = null) {
  if (task.collection) task = { ...task, progress: collectionProgress(task.collection) };
  const monitor = await monitorUpdateForTask(task);
  const outbox = await prepareIngestOutbox(observation, task);
  await chrome.storage.local.set({
    [TASK_KEY]: task, ...(monitor && { [MONITOR_KEY]: monitor }), ...(outbox && { [INGEST_OUTBOX_KEY]: outbox }),
  });
  if (task.trigger === "once" && ["closing", "paused", "completed"].includes(task.state)) {
    revokeOnceIngest(task.id);
  }
  if (outbox) {
    if (task.trigger === "once") {
      const failure = await flushOnceIngest(task, outbox);
      if (failure) throw new OnceIngestFailure(failure);
    } else {
      queueIngestFlush();
    }
  }
  if (monitor?.state === "paused") await clearMonitorAlarm();
  return task;
}

function releaseTab(task, state, reason = null) {
  return saveTask({
    ...task, state, reason, tabId: null, windowId: null,
    attachmentId: null, documentId: null, sessionId: null, openedAt: null,
    pageUrl: null, navigation: null, navigationStarted: null, step: null, closeState: null, closeReason: null,
  });
}

async function readSessionId() {
  return (await chrome.storage.session.get(SESSION_KEY))[SESSION_KEY];
}

function previewUrl(task) {
  return `${PREVIEW_URL}?task=${task.id}&attachment=${task.attachmentId}`;
}

async function getTab(tabId) {
  try {
    return await chrome.tabs.get(tabId);
  } catch {
    return null;
  }
}

async function previewContext(task) {
  const contexts = await chrome.runtime.getContexts({
    contextTypes: ["TAB"], windowIds: [task.windowId], documentUrls: [previewUrl(task)],
    ...(task.tabId !== null && { tabIds: [task.tabId] }),
  });
  return contexts.length === 1 ? contexts[0] : null;
}

async function ownedDocument(task) {
  if (!task.pageUrl) return (await previewContext(task))?.documentId === task.documentId;
  try {
    const [injection] = await chrome.scripting.executeScript({
      target: { tabId: task.tabId, documentIds: [task.documentId] }, world: "ISOLATED",
      func: () => ({ url: location.href, hidden: document.visibilityState === "hidden" }),
    });
    return injection?.result?.url === task.pageUrl && injection.result.hidden;
  } catch {
    return false;
  }
}

async function completeTask(task, nextState = task.closeState ?? "completed", closeReason = task.closeReason ?? null) {
  const attempt = { tabId: task.tabId, reason: null };
  closing = attempt;
  try {
    if (task.state !== "closing") task = await saveTask({ ...task, state: "closing", closeState: nextState, closeReason });
    // Check the document first and the tab's focus immediately before removal.
    const ownsDocument = await ownedDocument(task);
    const tab = await getTab(task.tabId);
    if (attempt.reason) return releaseTab(task, "paused", attempt.reason);
    if (!tab) return releaseTab(task, nextState, closeReason);
    const reason = tabPauseReason(task, tab);
    if (reason) return releaseTab(task, "paused", reason);
    if (!ownsDocument || tab.status !== "complete" || (task.pageUrl && tab.url !== task.pageUrl)) {
      return releaseTab(task, "paused", closeReason ?? "tab_taken_over");
    }
    try {
      await chrome.tabs.remove(task.tabId);
    } catch (error) {
      if (await getTab(task.tabId)) throw error;
    }
    return releaseTab(task, nextState, closeReason);
  } finally {
    closing = null;
  }
}

function tabPauseReason(task, tab) {
  if (tab.active || tab.highlighted) return "tab_selected";
  if (tab.incognito || tab.windowId !== task.windowId || tab.pinned || tab.groupId >= 0 || tab.splitViewId >= 0) {
    return "tab_taken_over";
  }
  if (tab.discarded || tab.frozen) return "tab_unavailable";
  return null;
}

async function reconcileTask(task) {
  if (!task || task.state === "completed" || task.state === "paused") return task;
  if (task.sessionId !== await readSessionId()) {
    const nextState = task.state === "closing" ? task.closeState ?? "completed" : "paused";
    return releaseTab(task, nextState, task.closeReason ?? "browser_restarted");
  }
  if (task.state === "closing") return completeTask(task);
  if (task.trigger === "once" && !onceIngestAuthorized(task.id)) {
    if (task.state === "running") return completeTask(task, "paused", "once_authorization_lost");
    const context = await previewContext(task);
    if (context) {
      return completeTask({ ...task, tabId: context.tabId, documentId: context.documentId }, "paused", "once_authorization_lost");
    }
    return releaseTab(task, "paused", "once_authorization_lost");
  }
  if (task.mode === "collection" && task.state === "running") {
    const reason = collectionInterruption(task, await getTab(task.tabId));
    return reason ? releaseTab(task, "paused", reason) : task;
  }

  const context = await previewContext(task);
  const tabId = task.tabId ?? context?.tabId;
  const opening = task.state === "opening";
  const waiting = opening && Date.now() - task.openedAt < OPEN_TIMEOUT_MS;
  if (!Number.isInteger(tabId)) return waiting ? task : releaseTab(task, "paused", "interrupted");
  const tab = await getTab(tabId);
  if (!tab) return releaseTab(task, "paused", "tab_closed");
  const reason = tabPauseReason(task, tab);
  if (reason) return releaseTab(task, "paused", reason);
  if (!opening && (tab.status === "loading" || context?.documentId !== task.documentId)) {
    return releaseTab(task, "paused", "tab_taken_over");
  }
  if (!opening) return task;
  if (tab.status !== "complete" || !context?.documentId) {
    if (!waiting) return releaseTab(task, "paused", "tab_unavailable");
    return task.tabId === null ? saveTask({ ...task, tabId }) : task;
  }
  return saveTask({ ...task, state: "running", tabId, documentId: context.documentId });
}

async function openTaskTab(task, action = "start") {
  let phase = "task_window_check";
  const diagnose = (options) => buildWorkerDiagnostic(action, "task_creation_failed", phase, options);
  try {
    let windowError;
    const window = await chrome.windows.getLastFocused({ windowTypes: ["normal"] }).catch((error) => {
      windowError = error;
      return null;
    });
    if (!window || window.type !== "normal" || window.incognito || !Number.isInteger(window.id)) {
      return {
        ok: false, error: "no_window",
        diagnostic: diagnose(windowError ? { code: "no_window", error: windowError } : { code: "no_window", type: "Rejected" }),
      };
    }
    phase = "task_session";
    let sessionId = await readSessionId();
    if (!sessionId) {
      sessionId = crypto.randomUUID();
      await chrome.storage.session.set({ [SESSION_KEY]: sessionId });
    }
    phase = "task_opening_write";
    const opening = await saveTask({
      ...task, state: "opening", reason: null, windowId: window.id, sessionId, tabId: null,
      documentId: null, attachmentId: crypto.randomUUID(), openedAt: Date.now(),
      ...(task.collection && { pageUrl: null, navigation: null, navigationStarted: null, step: null, visitedListPages: [] }),
    });
    phase = "task_tab_create";
    let tab;
    try {
      tab = await chrome.tabs.create({ windowId: window.id, active: false, url: previewUrl(opening) });
    } catch (error) {
      const diagnostic = diagnose({ code: "tab_unavailable", error });
      phase = "task_tab_save";
      return { ok: true, task: await releaseTab(opening, "paused", "tab_unavailable"), diagnostic };
    }
    if (tab.active || tab.highlighted) {
      const diagnostic = diagnose({ code: "tab_selected", type: "Rejected" });
      phase = "task_tab_save";
      return { ok: true, task: await releaseTab(opening, "paused", "tab_selected"), diagnostic };
    }
    phase = "task_tab_save";
    const created = Number.isInteger(tab.id) ? await saveTask({ ...opening, tabId: tab.id }) : opening;
    queueCollectionStep(created);
    return { ok: true, task: created };
  } catch (error) {
    throw new WorkerDiagnosticFailure(diagnose({ error }));
  }
}

function publicTask(task) {
  if (!task) return null;
  const { id, state, reason, tabId, windowId } = task;
  return {
    id, state, reason, tabId, windowId,
    ...(task.collection && { mode: task.mode, progress: task.progress }),
    ...(task.trigger && { trigger: task.trigger }),
  };
}

function collectionInterruption(task, tab) {
  if (collectionAction?.tabId === task.tabId && collectionAction.reason) return collectionAction.reason;
  return tab ? tabPauseReason(task, tab) : "tab_closed";
}

function queueCollectionStep(task) {
  if (collectionTimer !== null || (task?.state !== "opening" &&
      !(task?.mode === "collection" && task.state === "running"))) return;
  collectionTimer = setTimeout(() => {
    collectionTimer = null;
    serialize(async () => {
      let current = await reconcileTask(await readTask());
      if (current?.state === "opening") {
        queueCollectionStep(current);
        return;
      }
      if (current?.mode !== "collection" || current.state !== "running") return;
      if (current.trigger === "monitor") {
        const monitor = await readMonitor();
        if (monitor.state !== "enabled") {
          await stopScheduledTask(current, monitor.reason ?? "user_paused");
          return;
        }
      }
      collectionAction = {
        tabId: current.tabId, reason: null, onceTaskId: current.trigger === "once" ? current.id : null,
      };
      try {
        current = await runCollectionStep(current);
      } catch (error) {
        if (!(error instanceof OnceIngestFailure)) {
          const action = current.trigger === "once" ? "start-once" : "collection_step";
          console.error("盼之扩展诊断", buildWorkerDiagnostic(action, "worker_message_failed", "collection_step", { error }));
        }
        const latest = await readTask();
        if (latest?.id === current.id) {
          const reason = error instanceof OnceIngestFailure ? error.message
            : /quota.bytes/i.test(error?.message ?? "") ? "storage_limit" : "interrupted";
          if (latest.trigger === "once") await stopCollection(latest, collectionAction.reason ?? reason);
          else await releaseTab(latest, "paused", reason);
        }
        return;
      } finally {
        collectionAction = null;
      }
      queueCollectionStep(current);
    }).catch((error) => {
      console.error("盼之扩展诊断", buildWorkerDiagnostic("collection_step", "worker_message_failed", "collection_step", { error }));
    });
  }, COLLECTION_POLL_MS);
}

async function startOnceCollection(task) {
  const action = "start-once";
  let phase = "once_authorization";
  const diagnose = (options) => buildWorkerDiagnostic(action, "once_authorization_failed", phase, options);
  const reject = (error, diagnostic = diagnose({ code: error, type: "Rejected" })) => ({ ok: false, error, task, diagnostic });
  if (task && task.state !== "completed") return reject("task_busy");
  let id;
  let preflightFailure;
  try {
    phase = "once_permission_check";
    if (!await chrome.permissions.contains(COLLECTION_PERMISSION)) return reject("permission_required");
    phase = "once_authorization";
    id = crypto.randomUUID();
    const error = await authorizeOnceIngest(id, (event) => {
      const diagnostic = onceIngestDiagnostic(event);
      if (!diagnostic) return;
      console.info("盼之扩展连接诊断", diagnostic);
      if (diagnostic.code) preflightFailure = diagnostic;
    });
    if (error) return reject(error, preflightFailure?.code === error ? preflightFailure : undefined);
    const started = await openTaskTab({ id, mode: "collection", trigger: "once", collection: newCollection(1, 3) }, action);
    if (!started.ok) revokeOnceIngest(id);
    return started;
  } catch (error) {
    if (id) revokeOnceIngest(id);
    if (error instanceof WorkerDiagnosticFailure) throw error;
    throw new WorkerDiagnosticFailure(preflightFailure ?? diagnose({ error }));
  }
}

async function handleRequest(message, context = { action: "unrecognized" }) {
  context.phase = "task_status_read";
  const stored = await readTask();
  if (message.type === `${MESSAGE_PREFIX}status`) return { ok: true, task: stored };
  if (message.type === `${MESSAGE_PREFIX}start-once`) return startOnceCollection(stored);
  context.phase = "task_reconcile";
  const task = await reconcileTask(stored);
  if (message.type !== `${MESSAGE_PREFIX}pause`) queueCollectionStep(task);
  switch (message.type) {
    case `${MESSAGE_PREFIX}start`: {
      if (task && task.state !== "completed") return { ok: false, error: "task_busy", task };
      if (message.mode !== "collection") return openTaskTab({ id: crypto.randomUUID() });
      const collection = newCollection(message.maxPages, message.maxItems);
      if (!collection) return { ok: false, error: "invalid_limits", task };
      if (!await chrome.permissions.contains(COLLECTION_PERMISSION)) return { ok: false, error: "permission_required", task };
      return openTaskTab({ id: crypto.randomUUID(), mode: "collection", collection });
    }
    case `${MESSAGE_PREFIX}resume`:
      if (!task || message.taskId !== task.id) return { ok: false, error: "task_changed", task };
      if (task.state !== "paused") return { ok: false, error: "task_busy", task };
      if (task.trigger === "monitor") return { ok: false, error: "monitor_resume_required", task };
      if (task.trigger === "once") return { ok: false, error: "once_resume_forbidden", task };
      if (task.collection && !await chrome.permissions.contains(COLLECTION_PERMISSION)) {
        return { ok: false, error: "permission_required", task };
      }
      return openTaskTab(task, context.action);
    case `${MESSAGE_PREFIX}pause`:
      if (!task || message.taskId !== task.id) return { ok: false, error: "task_changed", task };
      if (task.state !== "running") return { ok: false, error: "task_busy", task };
      return { ok: true, task: await completeTask(task, "paused", "user_paused") };
    case `${MESSAGE_PREFIX}finish`:
      if (!task || message.taskId !== task.id) return { ok: false, error: "task_changed", task };
      if (task.state === "opening") return { ok: false, error: "task_busy", task };
      if (task.state === "completed") return { ok: true, task };
      if (task.state === "paused") return { ok: true, task: await releaseTab(task, "completed") };
      return { ok: true, task: await completeTask(task) };
    case `${MESSAGE_PREFIX}export`:
      if (!task?.collection || message.taskId !== task.id) return { ok: false, error: "task_changed", task };
      return { ok: true, task, rows: [...task.collection.listRows, ...task.collection.detailRows] };
    default:
      return { ok: false, error: "worker_error" };
  }
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (typeof message?.type !== "string" || !message.type.startsWith(MESSAGE_PREFIX) ||
      sender.id !== chrome.runtime.id) return;
  const previewReady = message.type === `${MESSAGE_PREFIX}preview-ready`;
  if (previewReady ? !sender.url?.startsWith(`${PREVIEW_URL}?`) : sender.url !== POPUP_URL) return;
  const action = message.type.slice(MESSAGE_PREFIX.length);
  const context = { action: DIAGNOSTIC_ACTIONS.has(action) ? action : "unrecognized", phase: "message_dispatch" };

  serialize(async () => {
    if (previewReady) {
      const task = await readTask();
      if (task?.state === "opening" && sender.url === previewUrl(task)) queueCollectionStep(await reconcileTask(task));
      return { ok: true };
    }
    if (message.type === `${MESSAGE_PREFIX}monitor-enable` || message.type === `${MESSAGE_PREFIX}monitor-resume`) {
      const task = await readTask();
      if (task?.trigger === "once" && ["opening", "running", "closing"].includes(task.state)) {
        return { ok: false, error: "task_busy" };
      }
    }
    if (message.type.startsWith(`${MESSAGE_PREFIX}monitor-`)) {
      context.phase = "monitor_request";
      return handleMonitorRequest(message);
    }
    if (message.type.startsWith(`${MESSAGE_PREFIX}ingest-`)) {
      context.phase = "ingest_request";
      return handleIngestRequest(message);
    }
    const response = await handleRequest(message, context);
    return { ...response, task: publicTask(response.task) };
  }).then((response) => {
    if (response.diagnostic) console.warn("盼之扩展诊断", response.diagnostic);
    if (!response.diagnostic && response.error === "worker_error") {
      const diagnostic = buildWorkerDiagnostic(context.action, "worker_message_failed", context.phase, {
        code: "worker_error", type: "Rejected",
      });
      console.warn("盼之扩展诊断", diagnostic);
      return sendResponse({ ...response, diagnostic });
    }
    return sendResponse(response);
  }, (error) => {
    const diagnostic = error instanceof WorkerDiagnosticFailure ? error.diagnostic
      : buildWorkerDiagnostic(context.action, "worker_message_failed", context.phase, { code: "worker_error", error });
    console.warn("盼之扩展诊断", diagnostic);
    return sendResponse({ ok: false, error: diagnostic.code ?? diagnostic.category, diagnostic });
  }).catch((error) => {
    const diagnostic = buildWorkerDiagnostic(context.action, "worker_message_failed", "message_response", { error });
    console.warn("盼之扩展诊断", diagnostic);
  });
  return true;
});

function interruptCollectionAction(reason) {
  if (!collectionAction) return;
  collectionAction.reason ??= reason;
  if (collectionAction.onceTaskId) revokeOnceIngest(collectionAction.onceTaskId);
}

function handleTabEvent(tabId, reason, { reconcile = false } = {}) {
  // Serialize persistence, but let a user action veto a removal already in progress.
  if (reason && closing?.tabId === tabId) closing.reason ??= reason;
  if (reason && collectionAction?.tabId === tabId) interruptCollectionAction(reason);
  serialize(async () => {
    const task = await readTask();
    if (tabId !== task?.tabId || !["opening", "running", "closing"].includes(task.state)) return;
    if (task.sessionId !== await readSessionId() || reconcile) {
      queueCollectionStep(await reconcileTask(task));
    } else {
      await releaseTab(task, "paused", reason);
    }
  }).catch((error) => {
    console.error("盼之扩展诊断", buildWorkerDiagnostic("tab_event", "worker_message_failed", "tab_event", { error }));
  });
}

chrome.tabs.onActivated.addListener(({ tabId }) => handleTabEvent(tabId, "tab_selected"));
chrome.tabs.onHighlighted.addListener(({ tabIds }) => {
  if (tabIds.length > 1) {
    for (const tabId of tabIds) handleTabEvent(tabId, "tab_selected");
  }
});

chrome.permissions.onRemoved.addListener(({ origins }) => {
  if (!origins?.includes(COLLECTION_PERMISSION.origins[0])) return;
  interruptCollectionAction("permission_required");
  serialize(async () => {
    await revokeMonitorPermission();
    const task = await readTask();
    if (task?.mode === "collection" && ["opening", "running"].includes(task.state)) {
      await releaseTab(task, "paused", "permission_required");
    }
  }).catch((error) => {
    console.error("盼之扩展诊断", buildWorkerDiagnostic("permission_removed", "worker_message_failed", "collection_permission_removed", { error }));
  });
});

registerMonitorEvents();
registerIngestEvents();
chrome.tabs.onRemoved.addListener((tabId) => handleTabEvent(tabId, "tab_closed"));
chrome.tabs.onDetached.addListener((tabId) => handleTabEvent(tabId, "tab_taken_over"));
chrome.tabs.onMoved.addListener((tabId) => handleTabEvent(tabId, "tab_taken_over"));
chrome.tabs.onReplaced.addListener((_addedTabId, removedTabId) => handleTabEvent(removedTabId, "tab_taken_over"));
chrome.tabs.onUpdated.addListener((tabId, change) => {
  if (change.discarded || change.frozen) handleTabEvent(tabId, "tab_unavailable");
  else if (change.pinned !== undefined || change.groupId !== undefined || change.splitViewId !== undefined) {
    handleTabEvent(tabId, "tab_taken_over");
  }
  else if (change.status || change.url) handleTabEvent(tabId, null, { reconcile: true });
});
