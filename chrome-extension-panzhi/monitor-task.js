const MONITOR_KEY = "backgroundMonitor";
const MONITOR_ALARM = "panzhi-background-monitor";
const MONITOR_DELAY_NOTICE_MS = 60_000;
const MONITOR_DEFAULTS = {
  state: "disabled", reason: null, intervalMinutes: 10, maxPages: 3, maxItems: 30,
  armedAt: null, lastTaskId: null, lastRunAt: null, lastFinishedAt: null,
  lastState: null, lastSkipReason: null, nextScheduledAt: null, lastDelayedAt: null,
};

async function readMonitor() {
  const stored = await chrome.storage.local.get(MONITOR_KEY);
  return { ...MONITOR_DEFAULTS, ...stored[MONITOR_KEY] };
}

async function saveMonitor(monitor) {
  await chrome.storage.local.set({ [MONITOR_KEY]: monitor });
  return monitor;
}

async function clearMonitorAlarm() {
  try {
    await chrome.alarms.clear(MONITOR_ALARM);
  } catch (error) {
    // Stored monitor state still prevents a queued alarm from starting work.
    console.error("无法清除盼之定时提醒。", error);
  }
}

function pausedMonitor(monitor, reason) {
  return { ...monitor, state: "paused", reason, armedAt: null, nextScheduledAt: null };
}

async function monitorUnavailableReason() {
  if (!(await readIngestState()).config) return "ingest_config_required";
  if (!await chrome.permissions.contains(COLLECTION_PERMISSION)) return "permission_required";
  return null;
}

async function syncMonitorAlarm(monitor, { replace = false, firedAt = null } = {}) {
  if (monitor.state === "enabled") {
    const reason = await monitorUnavailableReason();
    if (reason) monitor = await saveMonitor(pausedMonitor(monitor, reason));
  }
  if (monitor.state !== "enabled") {
    await clearMonitorAlarm();
    return { ...monitor, nextRunAt: null };
  }
  let alarm;
  try {
    alarm = await chrome.alarms.get(MONITOR_ALARM);
    if (!alarm || replace || alarm.scheduledTime < monitor.armedAt || alarm.periodInMinutes !== monitor.intervalMinutes) {
      await chrome.alarms.create(MONITOR_ALARM, {
        delayInMinutes: monitor.intervalMinutes,
        periodInMinutes: monitor.intervalMinutes,
      });
      alarm = await chrome.alarms.get(MONITOR_ALARM);
    }
  } catch (error) {
    alarm = null;
    console.error("无法安排盼之定时提醒。", error);
  }
  if (!alarm || alarm.periodInMinutes !== monitor.intervalMinutes) {
    monitor = await saveMonitor(pausedMonitor(monitor, "alarm_unavailable"));
    await clearMonitorAlarm();
    return { ...monitor, nextRunAt: null };
  }
  // Chrome may deliver a late alarm or discard it on restart. Retain the
  // scheduled time in either case so the user can see the missed interval.
  const scheduledAt = firedAt ?? monitor.nextScheduledAt;
  const lastDelayedAt = scheduledAt !== null && Date.now() - scheduledAt >= MONITOR_DELAY_NOTICE_MS
    ? scheduledAt : monitor.lastDelayedAt;
  const nextScheduledAt = alarm.scheduledTime;
  if (nextScheduledAt !== monitor.nextScheduledAt || lastDelayedAt !== monitor.lastDelayedAt) {
    monitor = await saveMonitor({ ...monitor, nextScheduledAt, lastDelayedAt });
  }
  return { ...monitor, nextRunAt: nextScheduledAt };
}

function monitorAccessStop(reason) {
  return COLLECTION_ACCESS_STOPS.has(reason) || reason === "permission_required";
}

// Called from saveTask while the shared worker queue owns both task and monitor state.
async function monitorUpdateForTask(task) {
  if (!task.collection) return null;
  const terminal = task.state === "completed" || task.state === "paused";
  const pauseReason = task.state === "paused" ? task.reason
    : task.state === "closing" && task.closeState === "paused" ? task.closeReason : null;
  const scheduled = task.trigger === "monitor";
  const starting = scheduled && task.state === "opening";
  if (!(scheduled && (starting || terminal || pauseReason)) && !monitorAccessStop(pauseReason)) return null;

  const monitor = await readMonitor();
  let updated = monitor;
  if (starting && (monitor.lastTaskId !== task.id || monitor.lastState !== "running")) {
    updated = {
      ...monitor, lastTaskId: task.id, lastRunAt: monitor.lastTaskId === task.id ? monitor.lastRunAt : Date.now(),
      lastFinishedAt: null, lastState: "running", lastSkipReason: null,
    };
  } else if (scheduled && terminal && (monitor.lastTaskId !== task.id || monitor.lastState !== task.state)) {
    updated = { ...monitor, lastTaskId: task.id, lastState: task.state, lastFinishedAt: Date.now() };
  }
  if (monitor.state === "enabled" && pauseReason && (scheduled || monitorAccessStop(pauseReason))) {
    updated = pausedMonitor(updated, pauseReason);
  }
  return updated === monitor ? null : updated;
}

async function stopScheduledTask(task, reason = "user_paused") {
  if (task?.trigger !== "monitor") return;
  if (task.state === "running") await completeTask(task, "paused", reason);
  if (task.state === "opening") await releaseTab(task, "paused", reason);
}

async function replyMonitor(ok, error = null, options = {}) {
  const monitor = await syncMonitorAlarm(await readMonitor(), options);
  return { ok, ...(error && { error }), monitor };
}

async function readMonitorStatus() {
  const monitor = await readMonitor();
  const alarm = monitor.state === "enabled" ? await chrome.alarms.get(MONITOR_ALARM) : null;
  const nextRunAt = alarm?.periodInMinutes === monitor.intervalMinutes ? alarm.scheduledTime : null;
  return { ok: true, monitor: { ...monitor, nextRunAt } };
}

function monitorSettings(message) {
  const { intervalMinutes = 10, maxPages = 3, maxItems = 30 } = message;
  if (!Number.isInteger(intervalMinutes) || intervalMinutes < 1 || intervalMinutes > 1440 ||
      !newCollection(maxPages, maxItems)) return null;
  return { intervalMinutes, maxPages, maxItems };
}

async function handleMonitorRequest(message) {
  const action = message.type.slice(`${MESSAGE_PREFIX}monitor-`.length);
  if (action === "status") return readMonitorStatus();
  const task = await reconcileTask(await readTask());
  const monitor = await readMonitor();
  if (action === "pause" || action === "disable") {
    if (action === "pause" && monitor.state !== "enabled") return replyMonitor(false, "monitor_state_changed");
    const updated = action === "pause" ? pausedMonitor(monitor, "user_paused")
      : { ...monitor, state: "disabled", reason: null, armedAt: null, nextScheduledAt: null };
    await saveMonitor(updated);
    await clearMonitorAlarm();
    await stopScheduledTask(task);
    return replyMonitor(true);
  }
  if (action !== "enable" && action !== "resume") return replyMonitor(false, "worker_error");
  if (monitor.state !== (action === "enable" ? "disabled" : "paused")) {
    return replyMonitor(false, "monitor_state_changed");
  }
  const settings = action === "enable" ? monitorSettings(message) : {};
  if (!settings) return replyMonitor(false, "invalid_limits");
  const reason = await monitorUnavailableReason();
  if (reason) return replyMonitor(false, reason);

  const resumable = task?.state === "paused" && (task.trigger === "monitor" || monitorAccessStop(task.reason));
  if (action === "enable" && resumable) {
    await saveMonitor(pausedMonitor({ ...monitor, ...settings }, task.reason));
    return replyMonitor(true);
  }
  if (action === "resume" && task?.state === "paused" && task.trigger !== "monitor") {
    return replyMonitor(false, "task_busy");
  }
  if (action === "resume" && resumable) {
    // Reopen a paused collection only after the user explicitly resumes it.
    // Keep the monitor paused if there is no usable browser window or tab.
    const reopened = await openTaskTab(task);
    if (!reopened.ok) return replyMonitor(false, reopened.error);
    if (reopened.task.state === "paused") {
      await saveMonitor(pausedMonitor(await readMonitor(), reopened.task.reason));
      return replyMonitor(true);
    }
    queueCollectionStep(reopened.task);
  } else {
    queueCollectionStep(task);
  }

  await saveMonitor({ ...await readMonitor(), ...settings, state: "enabled", reason: null,
    armedAt: Date.now(), nextScheduledAt: null });
  const reply = await replyMonitor(true, null, { replace: true });
  if (reply.monitor.state !== "enabled") await stopScheduledTask(await readTask(), reply.monitor.reason);
  return reply;
}

async function handleMonitorAlarm(alarm) {
  const armed = await readMonitor();
  if (armed.state !== "enabled" || alarm.scheduledTime < armed.armedAt) return;
  const task = await reconcileTask(await readTask());
  const monitor = await readMonitor();
  if (monitor.state !== "enabled") return;
  const synced = await syncMonitorAlarm(monitor, { firedAt: alarm.scheduledTime });
  if (synced.state !== "enabled") {
    await stopScheduledTask(task, synced.reason);
    return;
  }
  if (task && task.state !== "completed") {
    queueCollectionStep(task);
    if (synced.lastSkipReason !== "task_busy") {
      await saveMonitor({ ...await readMonitor(), lastSkipReason: "task_busy" });
    }
    return;
  }

  const started = await openTaskTab({
    id: crypto.randomUUID(), mode: "collection", trigger: "monitor",
    collection: newCollection(monitor.maxPages, monitor.maxItems),
  });
  if (!started.ok) {
    await saveMonitor(pausedMonitor(await readMonitor(), started.error));
    await clearMonitorAlarm();
    return;
  }
  queueCollectionStep(started.task);
}

function queueMonitorSync() {
  serialize(async () => {
    try {
      const task = await reconcileTask(await readTask());
      const monitor = await syncMonitorAlarm(await readMonitor());
      if (task?.trigger === "monitor" && monitor.state !== "enabled") {
        await stopScheduledTask(task, monitor.reason ?? "user_paused");
      } else {
        queueCollectionStep(task);
      }
    } catch (error) {
      await pauseMonitorAfterError(error);
    }
  }).catch((error) => console.error("无法记录盼之定时监控暂停状态。", error));
}

async function revokeMonitorPermission() {
  const monitor = await readMonitor();
  if (monitor.state === "enabled") await saveMonitor(pausedMonitor(monitor, "permission_required"));
  await clearMonitorAlarm();
}

async function pauseMonitorAfterError(error) {
  console.error("盼之定时监控无法继续。", error);
  const monitor = await readMonitor();
  if (monitor.state !== "enabled") return;
  await saveMonitor(pausedMonitor(monitor, "monitor_error"));
  await clearMonitorAlarm();
  await stopScheduledTask(await readTask(), "monitor_error");
}

function registerMonitorEvents() {
  chrome.alarms.onAlarm.addListener((alarm) => {
    if (alarm.name !== MONITOR_ALARM) return;
    serialize(async () => {
      try {
        await handleMonitorAlarm(alarm);
      } catch (error) {
        await pauseMonitorAfterError(error);
      }
    }).catch((error) => console.error("无法记录盼之定时监控暂停状态。", error));
  });
  chrome.runtime.onStartup.addListener(queueMonitorSync);
  chrome.runtime.onInstalled.addListener(queueMonitorSync);
  queueMonitorSync();
}
