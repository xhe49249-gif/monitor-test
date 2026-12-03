import assert from 'node:assert/strict';
import { detailPath, ids, listPath, waitFor, withCollectionFixture } from './collection-fixtures.mjs';

const ALARM_NAME = 'panzhi-background-monitor';
const limits = { intervalMinutes: 8, maxPages: 3, maxItems: 10 };
const fullRoundRequests = [listPath, `${listPath}?page=2`, ...ids.map(detailPath)];

async function run(browser, site) {
  await browser.evaluate(`${browser.baseUrl}/tests/fixtures/list.html`, 'true');
  const page = await browser.openExtensionPage();

  function send(action, fields = {}) {
    const message = JSON.stringify({ type: `background-task:${action}`, ...fields });
    return page.evaluate(`chrome.runtime.sendMessage(${message})`);
  }

  async function monitor(action = 'status', fields) {
    const result = await send(`monitor-${action}`, fields);
    assert.equal(result.ok, true, JSON.stringify(result));
    return result.monitor;
  }

  async function getTask() {
    const result = await send('status');
    assert.equal(result.ok, true, JSON.stringify(result));
    return result.task;
  }

  function expectTask(predicate, description, pollMs = 100) {
    return waitFor(async () => {
      const task = await getTask();
      return task && predicate(task) ? task : null;
    }, description, 25_000, pollMs);
  }

  function expectMonitor(predicate, description) {
    return waitFor(async () => {
      const state = await monitor();
      return predicate(state) ? state : null;
    }, description);
  }

  function readAlarm() {
    return page.evaluate(`chrome.alarms.get(${JSON.stringify(ALARM_NAME)})`);
  }

  function fireAlarm() {
    // Move the real alarm forward in this unpacked test installation. Chrome
    // still delivers onAlarm through the browser and can wake a stopped worker.
    return page.evaluate(`(async () => {
      const name = ${JSON.stringify(ALARM_NAME)};
      const when = Date.now() + 250;
      const fired = new Promise((resolve) => {
        const listener = (alarm) => {
          if (alarm.name !== name || alarm.scheduledTime < when) return;
          chrome.alarms.onAlarm.removeListener(listener);
          resolve(alarm);
        };
        chrome.alarms.onAlarm.addListener(listener);
      });
      await chrome.alarms.create(name, { when });
      return fired;
    })()`);
  }

  async function startRound(previousId) {
    await fireAlarm();
    const task = await expectTask((task) => task.id !== previousId && task.trigger === 'monitor', 'alarm starts one monitor round', 15);
    await browser.interceptTaskPage(task.id, site.origin, site.response);
    return task;
  }

  async function resumeRound(taskId) {
    const enabled = await monitor('resume');
    assert.equal(enabled.state, 'enabled');
    const task = await expectTask((task) => task.id === taskId && ['opening', 'running'].includes(task.state), 'monitor resumes the existing task', 15);
    await browser.interceptTaskPage(task.id, site.origin, site.response);
    return task;
  }

  function awaitCompletion(taskId) {
    return expectTask((task) => {
      if (task.id !== taskId) return false;
      assert.notEqual(task.state, 'paused', JSON.stringify({ task, requests: site.requests }));
      return task.state === 'completed';
    }, 'monitor round finishes');
  }

  const initialFocus = await browser.evaluateCurrent('({ visibility: document.visibilityState, focused: document.hasFocus(), url: location.href })');
  const initialTab = await page.evaluate('chrome.tabs.query({active:true,currentWindow:true}).then(([tab]) => tab.id)');
  await page.evaluate(`(() => {
    globalThis.monitorFocusEvents = [];
    chrome.tabs.onActivated.addListener(({tabId}) => monitorFocusEvents.push(['tab', tabId]));
    chrome.windows.onFocusChanged.addListener((windowId) => monitorFocusEvents.push(['window', windowId]));
    chrome.windows.onCreated.addListener(({id}) => monitorFocusEvents.push(['created', id]));
  })()`);

  assert.equal((await monitor()).state, 'disabled');
  await waitFor(() => page.evaluate(`document.querySelector('#monitor-status').textContent === '已关闭。'`),
    'monitor status is rendered in the popup');
  assert.equal(await page.evaluate(`document.querySelector('#monitor-availability').textContent.includes('休眠期间无法执行')`), true);
  await page.evaluate(`document.querySelector('#monitor-full-list').click()`);
  assert.equal(await page.evaluate(`document.querySelector('#monitor-size-limits').hidden`), true);
  await page.evaluate(`document.querySelector('#monitor-full-list').click()`);
  assert.equal(await page.evaluate(`document.querySelector('#monitor-size-limits').hidden`), false);
  assert.deepEqual(await page.evaluate('chrome.alarms.getAll()'), []);
  assert.equal(await getTask(), null);
  assert.deepEqual(site.requests, []);
  const unconfigured = await send('monitor-enable', limits);
  assert.equal(unconfigured.ok, false);
  assert.equal(unconfigured.error, 'ingest_config_required');
  assert.equal(await readAlarm(), undefined);
  await page.evaluate(`chrome.storage.local.set({ panzhiIngestConfig: {
    enabled: false, port: 8003, databaseId: 'a'.repeat(64), token: 'fixture-token-'.repeat(3),
  } })`);
  const initial = await monitor('enable', limits);
  assert.equal(initial.state, 'enabled');
  for (const [key, value] of Object.entries(limits)) assert.equal(initial[key], value);
  assert.ok(initial.nextRunAt > Date.now());
  assert.equal((await readAlarm()).scheduledTime, initial.nextRunAt);
  assert.deepEqual(site.requests, []);
  await page.evaluate(`chrome.alarms.create(${JSON.stringify(ALARM_NAME)}, { periodInMinutes: ${limits.intervalMinutes + 1} })`);
  assert.equal((await readAlarm()).periodInMinutes, limits.intervalMinutes + 1);
  assert.equal((await monitor()).nextRunAt, null);
  assert.equal((await readAlarm()).periodInMinutes, limits.intervalMinutes + 1);
  const overdueAt = await page.evaluate(`(async () => {
    const { backgroundMonitor } = await chrome.storage.local.get('backgroundMonitor');
    const nextScheduledAt = Date.now() - 120_000;
    await chrome.storage.local.set({ backgroundMonitor: { ...backgroundMonitor, nextScheduledAt } });
    return nextScheduledAt;
  })()`);
  await page.stopWorker();
  const repaired = await expectMonitor((state) => state.nextRunAt && state.lastDelayedAt === overdueAt,
    'worker recovers the alarm and records the missed schedule');
  assert.equal((await readAlarm()).periodInMinutes, limits.intervalMinutes);
  assert.ok(repaired.nextRunAt > Date.now());
  assert.deepEqual(site.requests, []);
  console.log('通过默认关闭、未配置接收端时阻断、状态查询无副作用，以及 Worker 恢复闹钟并记录过期调度。');

  site.setBehavior('hold_detail');
  const manual = await send('start', { mode: 'collection', maxPages: 3, maxItems: 10 });
  assert.equal(manual.ok, true, JSON.stringify(manual));
  await browser.interceptTaskPage(manual.task.id, site.origin, site.response);
  await waitFor(() => site.requests.includes(detailPath('B002')), 'manual detail is held');
  const manualRequests = [...site.requests];
  await fireAlarm();
  await expectMonitor((state) => state.lastSkipReason, 'alarm records skipping the live manual run');
  assert.equal((await getTask()).id, manual.task.id);
  assert.deepEqual(site.requests, manualRequests);
  site.setBehavior('normal');
  site.release('B002');
  await awaitCompletion(manual.task.id);
  console.log('通过手动任务运行时触发真实闹钟，未创建第二轮。');

  site.requests.length = 0;
  site.setBehavior('hold_detail');
  const previousWorker = await page.stopWorker();
  assert.equal(await page.workerTarget(), undefined);
  await fireAlarm();
  const woken = await waitFor(() => page.workerTarget(), 'the real alarm wakes the stopped service worker', 4_000, 15);
  assert.notEqual(woken, previousWorker);
  const scheduled = await expectTask((task) => task.trigger === 'monitor' && task.id !== manual.task.id, 'recovered worker starts scheduled task', 15);
  await browser.interceptTaskPage(scheduled.id, site.origin, site.response);
  await waitFor(() => site.requests.includes(detailPath('B002')), 'scheduled detail is held');
  const busy = await send('start', { mode: 'collection', maxPages: 3, maxItems: 10 });
  assert.equal(busy.ok, false);
  assert.equal(busy.error, 'task_busy');
  assert.equal((await getTask()).id, scheduled.id);
  assert.equal((await monitor()).intervalMinutes, limits.intervalMinutes);
  console.log('通过 Chrome 闹钟唤起已停止的 Worker，保留设置并执行单轮监控，期间手动启动被拒绝。');

  const paused = await monitor('pause');
  assert.equal(paused.state, 'paused');
  assert.equal(paused.reason, 'user_paused');
  assert.equal(await readAlarm(), undefined);
  const pausedTask = await expectTask((task) => task.id === scheduled.id && task.state === 'paused', 'pausing holds the running round');
  assert.equal(pausedTask.progress.done, 1);
  assert.equal((await send('resume', { taskId: scheduled.id })).ok, false);
  site.release('B002');
  const pauseRequests = [...site.requests];
  await fireAlarm();
  assert.equal((await monitor()).state, 'paused');
  assert.equal((await getTask()).id, scheduled.id);
  assert.deepEqual(site.requests, pauseRequests);

  site.setBehavior('normal');
  site.requests.length = 0;
  await resumeRound(scheduled.id);
  const completed = await awaitCompletion(scheduled.id);
  assert.equal(completed.progress.pending, 0);
  assert.deepEqual(site.requests, [detailPath('B002'), detailPath('C003')]);
  const afterResume = await expectMonitor((state) => state.lastState === 'completed', 'monitor records the completed round');
  assert.equal(afterResume.state, 'enabled');
  assert.ok(afterResume.lastFinishedAt >= afterResume.lastRunAt);
  assert.ok(await readAlarm());
  console.log('通过暂停清理闹钟并保存进度；手动恢复仅继续待处理详情。');

  let prior = completed;
  for (const [behavior, reason] of [['challenge', 'verification_required'], ['login', 'login_required'], ['access', 'access_restricted']]) {
    site.requests.length = 0;
    site.setBehavior(behavior);
    const next = await startRound(prior.id);
    const stopped = await expectTask((task) => task.id === next.id && task.state === 'paused', `${reason} stops the round`);
    assert.equal(stopped.reason, reason);
    assert.equal(stopped.progress.pending, 2);
    await expectMonitor((state) => state.state === 'paused' && state.reason === reason, `${reason} stops future rounds`);
    assert.equal(await readAlarm(), undefined);
    assert.deepEqual(site.requests, fullRoundRequests.slice(0, -1));

    site.setBehavior('normal');
    site.requests.length = 0;
    await resumeRound(stopped.id);
    prior = await awaitCompletion(stopped.id);
    assert.deepEqual(site.requests, [detailPath('B002'), detailPath('C003')]);
  }
  console.log('通过模拟验证码、登录失效及 HTTP 429，当前轮次和后续闹钟都暂停，经手动恢复才继续。');

  site.requests.length = 0;
  site.setBehavior('hold_detail');
  const interrupted = await startRound(prior.id);
  await waitFor(() => site.requests.includes(detailPath('B002')), 'detail navigation is pending before interrupted pause');
  // Recreate the durable state after the pause setting is committed, before
  // the normal request has closed the running task tab.
  await page.evaluate(`(async () => {
    const { backgroundMonitor } = await chrome.storage.local.get('backgroundMonitor');
    await chrome.storage.local.set({ backgroundMonitor: {
      ...backgroundMonitor, state: 'paused', reason: 'user_paused', armedAt: null,
    } });
  })()`);
  const interruptedWorker = await page.stopWorker();
  site.release('B002');
  prior = await expectTask((task) => task.id === interrupted.id && task.state === 'paused', 'a restarted worker honors the persisted pause');
  assert.notEqual(await page.workerTarget(), interruptedWorker);
  assert.equal(prior.progress.done, 1);
  assert.equal(prior.progress.pending, 2);
  assert.equal(await readAlarm(), undefined);
  assert.deepEqual(site.requests, fullRoundRequests.slice(0, -1));
  console.log('通过模拟暂停状态落盘后 Worker 中断，恢复时保留已读详情和待处理队列。');

  const beforeDisable = [...site.requests];
  assert.equal((await monitor('disable')).state, 'disabled');
  assert.equal(await readAlarm(), undefined);
  await fireAlarm();
  assert.equal((await monitor()).state, 'disabled');
  assert.equal((await getTask()).id, prior.id);
  assert.deepEqual(site.requests, beforeDisable);

  assert.equal((await send('finish', { taskId: prior.id })).ok, true);
  const fullList = await monitor('enable', { intervalMinutes: 8, maxPages: null, maxItems: null });
  assert.equal(fullList.state, 'enabled');
  assert.equal(fullList.maxPages, null);
  assert.equal(fullList.maxItems, null);
  site.setBehavior('normal');
  site.requests.length = 0;
  const fullListRound = await startRound(prior.id);
  await awaitCompletion(fullListRound.id);
  assert.deepEqual(site.requests, fullRoundRequests);
  await page.evaluate(`chrome.storage.local.remove('panzhiIngestConfig')`);
  await fireAlarm();
  await expectMonitor((state) => state.state === 'paused' && state.reason === 'ingest_config_required',
    'removing the receiver configuration blocks the next round');
  assert.equal((await getTask()).id, fullListRound.id);
  assert.equal(await readAlarm(), undefined);
  assert.deepEqual(site.requests, fullRoundRequests);
  assert.equal((await monitor('disable')).state, 'disabled');
  assert.equal(await page.evaluate('chrome.tabs.query({active:true,currentWindow:true}).then(([tab]) => tab.id)'), initialTab);
  const finalFocus = await browser.evaluateCurrent('({ visibility: document.visibilityState, focused: document.hasFocus(), url: location.href })');
  assert.deepEqual(finalFocus, initialFocus);
  assert.deepEqual(await page.evaluate('monitorFocusEvents'), []);
  console.log('通过监控不限页数、关闭后忽略迟到的闹钟，整个无头测试中原标签和窗口焦点未变。');
}

await withCollectionFixture(run);
