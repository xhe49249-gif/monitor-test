import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { openFixtureBrowser } from './browser-driver.mjs';

const extensionDirectory = fileURLToPath(new URL('../', import.meta.url));
const headed = process.argv.includes('--headed');
const checkWindowsFocus = headed && process.platform === 'win32';

async function windowsForeground() {
  const script = `
    Add-Type -Name Focus -Namespace BackgroundTabTest -MemberDefinition @'
    [DllImport("user32.dll")]
    public static extern IntPtr GetForegroundWindow();
'@
    [BackgroundTabTest.Focus]::GetForegroundWindow().ToInt64()
  `;
  const { stdout } = await promisify(execFile)('powershell.exe', [
    '-NoProfile', '-NonInteractive', '-EncodedCommand', Buffer.from(script, 'utf16le').toString('base64'),
  ], { windowsHide: true });
  return stdout.trim();
}

async function waitFor(check, description) {
  for (let attempt = 0; attempt < 50; attempt += 1) {
    const result = await check();
    if (result) return result;
    await delay(100);
  }
  throw new Error(`Chrome did not reach the expected state: ${description}`);
}

async function run(browser) {
  await browser.evaluate(`${browser.baseUrl}/tests/fixtures/list.html`, 'true');
  const page = await browser.openExtensionPage();
  function send(action, fields = {}) {
    const request = JSON.stringify({ type: `background-task:${action}`, ...fields });
    return page.evaluate(`chrome.runtime.sendMessage(${request})`);
  }

  function readTab(tabId) {
    return page.evaluate(`chrome.tabs.get(${tabId}).catch(() => null)`);
  }

  function readActive(windowId) {
    return page.evaluate(`chrome.tabs.query({ active: true, windowId: ${windowId} }).then(tabs => tabs[0].id)`);
  }

  function readPageFocus() {
    return browser.evaluateCurrent('({ visibility: document.visibilityState, focused: document.hasFocus(), url: location.href })');
  }

  async function expectState(state) {
    return waitFor(async () => {
      const response = await send('status');
      assert.equal(response.ok, true);
      return response.task?.state === state && response.task;
    }, `task is ${state}`);
  }

  async function start() {
    assert.equal((await send('start')).ok, true);
    return expectState('running');
  }

  assert.deepEqual(await send('status'), { ok: true, task: null });
  const current = await page.evaluate('chrome.windows.getLastFocused({ populate: true })');
  const userTab = current.tabs.find((tab) => tab.active).id;
  const unrelated = await page.evaluate(`chrome.tabs.create({ windowId: ${current.id}, active: false, url: 'about:blank#local-unrelated' })`);
  const initialFocus = await readPageFocus();
  const systemFocus = checkWindowsFocus ? await windowsForeground() : null;
  await page.evaluate(`(() => {
    globalThis.taskTestFocusEvents = [];
    chrome.tabs.onActivated.addListener(({ tabId }) => taskTestFocusEvents.push(['tab', tabId]));
    chrome.windows.onFocusChanged.addListener((windowId) => taskTestFocusEvents.push(['window', windowId]));
  })()`);

  const first = await start();
  assert.match(first.id, /^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/i);
  assert.equal(first.windowId, current.id);
  assert.notEqual(first.tabId, userTab);
  const preview = await page.evaluate(`chrome.runtime.getContexts({ contextTypes: ['TAB'], tabIds: [${first.tabId}] })`);
  assert.equal(preview.length, 1);
  assert.match(preview[0].documentUrl, new RegExp(`^chrome-extension://${page.id}/task-preview\\.html\\?task=${first.id}&`));
  assert.equal((await readTab(first.tabId)).active, false);
  assert.equal(await readActive(current.id), userTab);
  assert.deepEqual(await readPageFocus(), initialFocus);
  assert.equal((await send('start')).error, 'task_busy');
  assert.equal((await send('finish', { taskId: 'invalid-task', tabId: unrelated.id })).error, 'task_changed');
  const completed = await send('finish', { taskId: first.id, tabId: unrelated.id });
  assert.equal(completed.task.state, 'completed');
  assert.equal(await readTab(first.tabId), null);
  assert.ok(await readTab(unrelated.id));
  assert.equal(await readActive(current.id), userTab);
  assert.deepEqual(await readPageFocus(), initialFocus);
  assert.deepEqual(await page.evaluate('taskTestFocusEvents'), []);
  console.log('通过 Chrome 实际标签管理：创建非活动的本地任务标签，拒绝错误任务 ID，结束后只关闭自建标签');
  console.log('通过前台焦点：Chrome 活动标签、原页面焦点和可见性保持一致，未收到标签激活或窗口焦点切换事件');
  if (checkWindowsFocus) {
    const endingFocus = await windowsForeground();
    if (systemFocus === '0' || endingFocus === '0') {
      console.log('Windows 前台句柄不可用，仅验证了 Chrome 内部焦点');
    } else {
      assert.equal(endingFocus, systemFocus);
      console.log('通过 Windows 前台焦点：开始和结束时的系统前台窗口句柄相同');
    }
  }

  const second = await start();
  assert.notEqual(second.id, first.id);
  await page.evaluate(`chrome.tabs.update(${second.tabId}, { active: true })`);
  const selected = await expectState('paused');
  assert.equal(selected.id, second.id);
  assert.equal(selected.reason, 'tab_selected');
  assert.equal(selected.tabId, null);
  assert.equal(await readActive(current.id), second.tabId);
  await page.evaluate(`chrome.tabs.update(${userTab}, { active: true })`);
  assert.equal((await send('resume', { taskId: second.id })).ok, true);
  const resumed = await expectState('running');
  assert.equal(resumed.id, second.id);
  assert.notEqual(resumed.tabId, second.tabId);
  assert.equal(await readActive(current.id), userTab);
  assert.equal((await readTab(resumed.tabId)).active, false);

  const stoppedWorker = await page.stopWorker();
  const afterStop = await expectState('running');
  assert.deepEqual(afterStop, resumed);
  const restarted = await page.workerTarget();
  assert.ok(restarted);
  assert.notEqual(restarted, stoppedWorker);
  assert.equal(await readActive(current.id), userTab);
  assert.equal((await send('finish', { taskId: second.id })).task.state, 'completed');
  assert.equal(await readTab(resumed.tabId), null);
  assert.ok(await readTab(second.tabId));
  assert.ok(await readTab(unrelated.id));
  console.log('通过任务恢复：用户选中后立即暂停；恢复沿用任务 ID 并创建新后台标签；强制回收 Worker 后还原运行状态且不重复开标签');

  const pinned = await start();
  await page.evaluate(`chrome.tabs.update(${pinned.tabId}, { pinned: true })`);
  assert.equal((await expectState('paused')).reason, 'tab_taken_over');
  assert.equal((await send('finish', { taskId: pinned.id })).task.state, 'completed');
  assert.ok((await readTab(pinned.tabId)).pinned);
  console.log('通过用户接管：置顶任务标签后暂停，结束任务时保留用户已接管的标签');

  const closed = await start();
  await page.evaluate(`chrome.tabs.remove(${closed.tabId})`);
  assert.equal((await expectState('paused')).reason, 'tab_closed');
  const pausedWorker = await page.stopWorker();
  assert.equal((await expectState('paused')).reason, 'tab_closed');
  assert.notEqual(await page.workerTarget(), pausedWorker);
  assert.equal(await readActive(current.id), userTab);
  console.log('通过标签手动关闭：暂停原因在 Worker 回收后保持，状态检查未自动重开标签');

  assert.equal((await send('finish', { taskId: closed.id })).task.state, 'completed');
  const oldSession = await start();
  await page.evaluate("chrome.storage.session.remove('backgroundTabSession')");
  const sessionMismatch = await expectState('paused');
  assert.equal(sessionMismatch.id, oldSession.id);
  assert.equal(sessionMismatch.reason, 'browser_restarted');
  assert.equal(sessionMismatch.tabId, null);
  assert.ok(await readTab(oldSession.tabId));
  assert.equal(await readActive(current.id), userTab);
  console.log('通过模拟浏览器会话更换：旧任务 ID 保留，历史标签失去任务归属，未被关闭或重新绑定');
}

const browser = await openFixtureBrowser({ extensionDirectory, headed });
try {
  await run(browser);
} finally {
  await browser.close();
}
