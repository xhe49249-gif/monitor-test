const INGEST_CONFIG_KEY = "panzhiIngestConfig";
const INGEST_OUTBOX_KEY = "panzhiIngestOutbox";
const INGEST_ALARM = "panzhi-ingest-outbox";
const INGEST_API = "/api/collectors/panzhi";
const INGEST_REQUEST_OPTIONS = { credentials: "omit", redirect: "error", cache: "no-store" };
const INGEST_RETRY_MS = 60_000;
const CONNECTION_ERROR_TYPES = new Set([
  "Error", "TypeError", "AbortError", "TimeoutError", "NotAllowedError", "InvalidStateError", "SecurityError", "NetworkError",
]);
let ingestFlushing = false;
let ingestFlushRequested = false;
let activeIngestRequest = null;
let onceIngest = null;

function hasIngestPermission(port) {
  return chrome.permissions.contains({ origins: [`http://127.0.0.1:${port}/*`] });
}

function emitIngestDiagnostic(reportDiagnostic, category, phase, type, message, details = {}) {
  try {
    reportDiagnostic?.({ category, phase, type, message, ...details });
  } catch {
    // Diagnostics cannot change the outcome of an ingest operation.
  }
}

function connectionDiagnostic(reportDiagnostic, phase, type, message, details) {
  const category = details?.code ? "connection_verification_failed" : "connection_verification";
  emitIngestDiagnostic(reportDiagnostic, category, phase, type, message, details);
}

function connectionException(reportDiagnostic, phase, error, message, details) {
  const type = CONNECTION_ERROR_TYPES.has(error?.name) ? error.name : "UnknownError";
  connectionDiagnostic(reportDiagnostic, phase, type, message, details);
}

function connectionHttpDiagnostic(reportDiagnostic, phase, response, message, code) {
  if (!reportDiagnostic) return;
  const details = {};
  if (Number.isInteger(response.status) && response.status >= 100 && response.status <= 599) {
    details.httpStatus = response.status;
  }
  if (code) details.code = code;
  connectionDiagnostic(reportDiagnostic, phase, "http_response", message, details);
}

async function readIngestState() {
  const stored = await chrome.storage.local.get([INGEST_CONFIG_KEY, INGEST_OUTBOX_KEY]);
  return {
    config: stored[INGEST_CONFIG_KEY] ?? null,
    outbox: stored[INGEST_OUTBOX_KEY] ?? { port: null, databaseId: null, items: [], error: null, retryAt: null },
  };
}

async function saveIngestOutbox(outbox) {
  await chrome.storage.local.set({ [INGEST_OUTBOX_KEY]: outbox });
}

async function armIngestRetry(when = Date.now() + INGEST_RETRY_MS, replace = false) {
  const alarm = await chrome.alarms.get(INGEST_ALARM);
  if (replace || !alarm || alarm.scheduledTime > when) await chrome.alarms.create(INGEST_ALARM, { when });
}

function makeIngestEntries(observation, submissionId) {
  const captured_at = new Date().toISOString();
  return observation.records.map((record) => ({
    submission_id: submissionId(observation.stage, record.商品编号),
    captured_at, stage: observation.stage, record,
  }));
}

async function authorizeOnceIngest(taskId, reportDiagnostic) {
  const reject = (code, message) => {
    emitIngestDiagnostic(reportDiagnostic, "once_authorization_failed", "once_authorization", "rejected", message, { code });
    return code;
  };
  const { config, outbox } = await readIngestState();
  if (!config || config.enabled !== false || activeIngestRequest || onceIngest) {
    return reject("once_ingest_not_ready", "本机连接未配置、自动提交未暂停或已有提交活动。");
  }
  if (outbox.items.length) return reject("once_queue_pending", "待提交队列非空。");
  if ((await readMonitor()).state !== "disabled" || await chrome.alarms.get(MONITOR_ALARM)) {
    return reject("once_monitor_active", "定时监控尚未关闭。");
  }
  if (await chrome.alarms.get(INGEST_ALARM)) {
    return reject("once_ingest_not_ready", "提交重试闹钟仍存在。");
  }
  const { error } = await verifyIngestConnection(config, reportDiagnostic);
  if (error) return error;
  // Authorization deliberately lives only in this Worker instance. A restart
  // must never retry a request that could already have reached the receiver.
  onceIngest = { taskId, config, stages: new Set(), controller: new AbortController() };
  return null;
}

function onceIngestAuthorized(taskId) {
  return onceIngest !== null && onceIngest.taskId === taskId;
}

function revokeOnceIngest(taskId) {
  if (!onceIngestAuthorized(taskId)) return;
  onceIngest.controller.abort();
  onceIngest = null;
}

function onceIngestConfigMatches(config, authorization) {
  const bound = authorization.config;
  return config?.enabled === false && config.port === bound.port && config.databaseId === bound.databaseId && config.token === bound.token;
}

function prepareOnceOutbox(observation, task, config, outbox) {
  const authorization = onceIngest;
  if (!onceIngestAuthorized(task.id) || !onceIngestConfigMatches(config, authorization) || outbox.items.length) {
    throw new Error("once_authorization_lost");
  }
  const stage = observation.stage;
  const listIds = new Set(task.collection.listRows.map((row) => row.商品编号));
  const ids = new Set(observation.records.map((record) => record.商品编号));
  const repeated = [...ids].some((id) => authorization.stages.has(`${stage}:${id}`));
  const invalid = [...ids].some((id) => typeof id !== "string" || !/^[A-Za-z0-9_-]{1,64}$/.test(id) || !listIds.has(id));
  if (task.collection.maxPages !== 1 || task.collection.maxItems !== 3 || listIds.size > 3 ||
      ids.size !== observation.records.length || repeated || invalid ||
      (stage === "list" && (ids.size !== listIds.size || authorization.stages.size !== 0)) ||
      (stage === "detail" && (ids.size !== 1 || [...ids].some((id) => !authorization.stages.has(`list:${id}`)))) ||
      (stage !== "list" && stage !== "detail")) {
    throw new Error("once_ingest_failed");
  }
  const items = makeIngestEntries(observation, (kind, id) => `once:${task.id}:${kind}:${id}`);
  for (const id of ids) authorization.stages.add(`${stage}:${id}`);
  return { port: config.port, databaseId: config.databaseId, items, error: null, retryAt: null, onceTaskId: task.id };
}

async function prepareIngestOutbox(observation, task) {
  if (!observation?.records.length) return null;
  const { config, outbox } = await readIngestState();
  if (task?.trigger === "once") return prepareOnceOutbox(observation, task, config, outbox);
  if (!config) return null;
  if (outbox.onceTaskId) return null;
  const entries = makeIngestEntries(observation, () => crypto.randomUUID());

  // Schedule recovery before saving so a Worker restart between saving and sending keeps the new entries runnable.
  if (config.enabled && (!outbox.error || outbox.retryAt)) await armIngestRetry();
  return { ...outbox, port: config.port, databaseId: config.databaseId, items: [...outbox.items, ...entries] };
}

function ingestStatus({ config, outbox }) {
  return {
    configured: config !== null,
    enabled: config?.enabled === true,
    port: config?.port ?? outbox.port ?? 8003,
    databaseId: config?.databaseId ?? outbox.databaseId ?? null,
    pending: outbox.items.length,
    error: outbox.error,
    retryAt: outbox.retryAt,
  };
}

async function setIngestFailure(outbox, error, retry) {
  const retryAt = retry ? Date.now() + INGEST_RETRY_MS : null;
  await saveIngestOutbox({ ...outbox, error, retryAt });
  if (retryAt) await armIngestRetry(retryAt, true);
  else await chrome.alarms.clear(INGEST_ALARM);
}

async function peekIngestItem() {
  const { config, outbox } = await readIngestState();
  const entry = outbox.items[0];
  if (!config?.enabled || !entry || outbox.onceTaskId) {
    await chrome.alarms.clear(INGEST_ALARM);
    return null;
  }
  if (outbox.port !== config.port || outbox.databaseId !== config.databaseId) {
    await setIngestFailure(outbox, "ingest_destination_changed", false);
    return null;
  }
  if (outbox.error && !outbox.retryAt) return null;
  if (!await hasIngestPermission(config.port)) {
    await setIngestFailure(outbox, "ingest_permission_required", false);
    return null;
  }
  if (outbox.retryAt > Date.now()) {
    await armIngestRetry(outbox.retryAt);
    return null;
  }

  // Leave a recovery alarm even if the extension is terminated while the request is in flight.
  await armIngestRetry();
  const controller = new AbortController();
  activeIngestRequest = controller;
  return { config, entry, controller };
}

function ingestAuthHeaders(config) {
  return { Authorization: `Bearer ${config.token}`, "X-Panzhi-Database-Id": config.databaseId };
}

function ingestHttpFailure(response) {
  if (response.status === 401 || response.status === 403) return { error: "ingest_unauthorized", retry: false };
  if (response.status === 412) return { error: "ingest_database_mismatch", retry: false };
  if (response.status >= 500 || response.status === 408 || response.status === 429) {
    return { error: "ingest_unreachable", retry: true };
  }
  return { error: "ingest_rejected", retry: false };
}

async function checkIngestHealth(config, signal, reportDiagnostic) {
  connectionDiagnostic(reportDiagnostic, "health", "request_issued", "发起本机 GET /health 请求。");
  const health = await fetch(`http://127.0.0.1:${config.port}/health`, { ...INGEST_REQUEST_OPTIONS, signal });
  const healthOk = health.ok;
  connectionHttpDiagnostic(reportDiagnostic, "health", health, "收到本机健康检查响应。", healthOk ? undefined : "ingest_unreachable");
  if (!healthOk) return { error: "ingest_unreachable", retry: true };
  const service = await health.json().catch(() => null);
  const databaseMatches = service?.database?.id === config.databaseId;
  if (!databaseMatches) {
    connectionDiagnostic(reportDiagnostic, "database", "database_check", "本机服务数据库与扩展配置不匹配。", {
      databaseMatches, code: "ingest_database_mismatch",
    });
    return { error: "ingest_database_mismatch", retry: false };
  }
  connectionDiagnostic(reportDiagnostic, "database", "database_check", "本机服务数据库与扩展配置匹配。", { databaseMatches });
  if (service.status !== "healthy" || service.mode !== "normal" || service.database.mode !== "read_write" ||
      service.database.status !== "ready") {
    connectionDiagnostic(reportDiagnostic, "health", "rejected", "本机服务未处于可写就绪状态。", {
      code: "ingest_service_read_only",
    });
    return { error: "ingest_service_read_only", retry: true };
  }
  return {};
}

async function verifyIngestConnection(config, reportDiagnostic) {
  let permitted;
  try {
    permitted = await hasIngestPermission(config.port);
  } catch (error) {
    connectionException(reportDiagnostic, "local_permission", error, "本机 FastAPI 权限查询失败。", {
      permissionCheckSucceeded: false, code: "ingest_permission_check_failed",
    });
    throw error;
  }
  if (!permitted) {
    connectionDiagnostic(reportDiagnostic, "local_permission", "permission_result", "未授予本机 FastAPI 权限。", {
      permissionCheckSucceeded: true, permitted: false, code: "ingest_permission_required",
    });
    return { error: "ingest_permission_required" };
  }
  connectionDiagnostic(reportDiagnostic, "local_permission", "permission_result", "已授予本机 FastAPI 权限。", {
    permissionCheckSucceeded: true, permitted: true,
  });
  let signal;
  try {
    signal = AbortSignal.timeout(5_000);
  } catch (error) {
    connectionException(reportDiagnostic, "connection_setup", error, "无法初始化本机连接的超时控制。", {
      code: "ingest_timeout_setup_failed",
    });
    throw error;
  }
  let phase = "health";
  try {
    const health = await checkIngestHealth(config, signal, reportDiagnostic);
    if (health.error) return health;
    phase = "connection";
    connectionDiagnostic(reportDiagnostic, phase, "request_issued", "发起本机 GET /connection 请求。");
    const response = await fetch(`http://127.0.0.1:${config.port}${INGEST_API}/connection`, {
      ...INGEST_REQUEST_OPTIONS, headers: ingestAuthHeaders(config), signal,
    });
    const result = response.status === 204 ? {} : ingestHttpFailure(response);
    connectionHttpDiagnostic(reportDiagnostic, phase, response, "收到本机连接验证响应。", result.error);
    return result;
  } catch (error) {
    connectionException(reportDiagnostic, phase, error, "本机 GET 请求未返回可用结果。", { code: "ingest_unreachable" });
    return { error: "ingest_unreachable" };
  }
}

async function submitIngestItem({ config, entry, controller }) {
  const baseUrl = `http://127.0.0.1:${config.port}`;
  const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(5_000)]);
  try {
    const health = await checkIngestHealth(config, signal);
    if (health.error) return health;
    signal.throwIfAborted();
    const response = await fetch(`${baseUrl}${INGEST_API}/observations`, {
      ...INGEST_REQUEST_OPTIONS, method: "POST",
      headers: { ...ingestAuthHeaders(config), "Content-Type": "application/json" },
      body: JSON.stringify(entry),
      signal,
    });
    if (!response.ok) return ingestHttpFailure(response);
    const result = await response.json().catch(() => null);
    if (Number.isSafeInteger(result?.account_id) && result.account_id > 0 &&
        Number.isSafeInteger(result?.observation_id) && result.observation_id > 0 && typeof result.duplicate === "boolean") return {};
    return { error: "ingest_unconfirmed", retry: false };
  } catch {
    return { error: "ingest_unreachable", retry: true };
  }
}

async function flushOnceIngest(task, outbox) {
  const authorization = onceIngest;
  if (!onceIngestAuthorized(task.id) || outbox.onceTaskId !== task.id) return "once_authorization_lost";
  let current = outbox;
  while (current.items.length) {
    const reason = collectionInterruption(task, await getTab(task.tabId));
    if (reason || !onceIngestAuthorized(task.id) || authorization.controller.signal.aborted) {
      return reason ?? "once_authorization_lost";
    }
    if (!await hasIngestPermission(authorization.config.port)) return "ingest_permission_required";
    const entry = current.items[0];
    const result = await submitIngestItem({ config: authorization.config, entry, controller: authorization.controller });
    if (!onceIngestAuthorized(task.id)) return collectionAction?.reason ?? "once_authorization_lost";
    if (result.error) {
      await saveIngestOutbox({ ...current, error: result.error, retryAt: null });
      return "once_ingest_failed";
    }
    const items = current.items.slice(1);
    current = { ...current, items, onceTaskId: items.length ? task.id : null };
    await saveIngestOutbox(current);
  }
  return null;
}

async function settleIngestItem(current, result) {
  if (current.controller.signal.aborted) return false;
  const { config, outbox } = await readIngestState();
  if (!config?.enabled || config.port !== current.config.port || config.token !== current.config.token ||
      config.databaseId !== current.config.databaseId ||
      outbox.items[0]?.submission_id !== current.entry.submission_id) return false;
  if (result.error) {
    await setIngestFailure(outbox, result.error, result.retry);
    return false;
  }
  await saveIngestOutbox({ ...outbox, items: outbox.items.slice(1), error: null, retryAt: null });
  return true;
}

function queueIngestFlush() {
  ingestFlushRequested = true;
  if (ingestFlushing) return;
  ingestFlushing = true;
  (async () => {
    while (ingestFlushRequested) {
      ingestFlushRequested = false;
      let current = await serialize(peekIngestItem);
      while (current) {
        const result = await submitIngestItem(current);
        if (activeIngestRequest === current.controller) activeIngestRequest = null;
        if (!await serialize(() => settleIngestItem(current, result))) break;
        current = await serialize(peekIngestItem);
      }
    }
  })().catch(() => console.error("盼之自动提交队列暂不可用。"))
    .finally(() => {
      ingestFlushing = false;
      if (ingestFlushRequested) queueIngestFlush();
    });
}

async function handleIngestRequest(message) {
  const state = await readIngestState();
  const { config, outbox } = state;
  const status = ingestStatus(state);
  const action = message.type.slice(`${MESSAGE_PREFIX}ingest-`.length);
  const reject = (error) => ({ ok: false, error, ingest: status });
  if (action === "status") return { ok: true, ingest: status };
  if (onceIngest) return reject("once_ingest_not_ready");
  if (action === "pause") {
    if (config?.enabled) await chrome.storage.local.set({ [INGEST_CONFIG_KEY]: { ...config, enabled: false } });
    activeIngestRequest?.abort();
    await chrome.alarms.clear(INGEST_ALARM);
    return { ok: true, ingest: ingestStatus(await readIngestState()) };
  }
  if (action === "configure") {
    const { port, databaseId } = message;
    const sameDestination = config?.port === port && config.databaseId === databaseId;
    const token = message.token || (sameDestination ? config.token : null);
    if (!Number.isInteger(port) || port < 1 || port > 65535 || typeof token !== "string" ||
        !/^[\x21-\x7E]{32,256}$/.test(token) || typeof databaseId !== "string" || !/^[0-9a-f]{64}$/.test(databaseId)) {
      return reject("ingest_invalid_config");
    }
    if (outbox.items.length && (outbox.port !== port || outbox.databaseId !== databaseId)) {
      return reject("ingest_destination_changed");
    }
    if (config?.enabled) return reject("ingest_pause_required");
    const next = { enabled: false, port, token, databaseId };
    const { error } = await verifyIngestConnection(next);
    if (error) return reject(error);
    await chrome.storage.local.setAccessLevel({ accessLevel: "TRUSTED_CONTEXTS" });
    await chrome.storage.local.set({
      [INGEST_CONFIG_KEY]: next,
      [INGEST_OUTBOX_KEY]: { ...outbox, port, databaseId, error: null, retryAt: null },
    });
    return { ok: true, ingest: ingestStatus(await readIngestState()) };
  }
  if (action !== "enable" && action !== "retry") return reject("worker_error");
  if (outbox.onceTaskId) return reject("once_queue_pending");
  if (!config || (action === "retry" && !config.enabled)) return reject("ingest_invalid_config");
  if (action === "enable") {
    const { error } = await verifyIngestConnection(config);
    if (error) return reject(error);
  } else if (!await hasIngestPermission(config.port)) {
    return reject("ingest_permission_required");
  }
  if (outbox.items.length) await armIngestRetry();
  await chrome.storage.local.set({
    [INGEST_CONFIG_KEY]: { ...config, enabled: true },
    [INGEST_OUTBOX_KEY]: { ...outbox, error: null, retryAt: null },
  });
  queueIngestFlush();
  return { ok: true, ingest: ingestStatus(await readIngestState()) };
}

function registerIngestEvents() {
  chrome.storage.local.setAccessLevel({ accessLevel: "TRUSTED_CONTEXTS" }).catch(() => {});
  chrome.alarms.onAlarm.addListener((alarm) => {
    if (alarm.name === INGEST_ALARM) queueIngestFlush();
  });
  chrome.runtime.onStartup.addListener(queueIngestFlush);
  queueIngestFlush();
}
