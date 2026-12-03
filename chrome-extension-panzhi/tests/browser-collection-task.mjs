import assert from 'node:assert/strict';
import { detailPath, ids, listPath, prices, waitFor, withCollectionFixture } from './collection-fixtures.mjs';

async function run(browser, site) {
  await browser.evaluate(`${browser.baseUrl}/tests/fixtures/list.html`, 'true');
  const page = await browser.openExtensionPage();
  function send(action, fields = {}) {
    const request = JSON.stringify({ type: `background-task:${action}`, ...fields });
    return page.evaluate(`chrome.runtime.sendMessage(${request})`);
  }

  async function getTask() {
    const status = await send('status');
    assert.equal(status.ok, true, JSON.stringify(status));
    return status.task;
  }

  function expectTask(predicate, description, timeout) {
    return waitFor(async () => {
      const task = await getTask();
      if (task && predicate(task)) return task;
      return null;
    }, description, timeout);
  }

  async function start(options = {}) {
    const response = await send('start', { mode: 'collection', maxPages: 3, maxItems: 10, ...options });
    assert.equal(response.ok, true, JSON.stringify(response));
    await browser.interceptTaskPage(response.task.id, site.origin, site.response);
    return response.task;
  }

  async function getExport(taskId) {
    const result = await send('export', { taskId });
    assert.equal(result.ok, true, JSON.stringify(result));
    return result.rows;
  }

  const current = await page.evaluate('chrome.windows.getLastFocused({ populate: true })');
  const original = current.tabs.find((tab) => tab.active);
  const readFocus = () => browser.evaluateCurrent('({ visibility: document.visibilityState, focused: document.hasFocus(), url: location.href })');
  const initialFocus = await readFocus();
  await page.evaluate(`(() => {
    globalThis.collectionFocusEvents = [];
    chrome.tabs.onActivated.addListener(({ tabId }) => collectionFocusEvents.push(['tab', tabId]));
    chrome.windows.onFocusChanged.addListener((windowId) => collectionFocusEvents.push(['window', windowId]));
  })()`);
  assert.equal(await getTask(), null);
  assert.deepEqual(site.requests, []);

  site.setBehavior('hold_detail');
  const started = await start();
  assert.equal(started.mode, 'collection');
  await expectTask((task) => {
    assert.notEqual(task.state, 'paused', JSON.stringify({ task, requests: site.requests }));
    return site.requests.includes(detailPath('B002'));
  }, 'second detail request is held');
  const midway = await expectTask((task) => task.progress?.done === 1, 'the first detail is durably saved');
  assert.equal(midway.id, started.id);
  assert.equal(midway.progress.pages, 2);
  assert.equal(midway.progress.items, 3);
  assert.equal(midway.progress.pending, 2);
  assert.deepEqual(site.requests, [listPath, `${listPath}?page=2`, detailPath('A001'), detailPath('B002')]);

  const removedWorker = await page.stopWorker();
  site.setBehavior('normal');
  site.release('B002');
  await waitFor(() => site.requests.includes(detailPath('C003')), 'resumption from the browser load event');
  const completed = await expectTask((task) => task.state === 'completed', 'resumed worker completes the task');
  assert.equal(completed.id, started.id);
  assert.equal(completed.progress.done, 3);
  assert.equal(completed.progress.pending, 0);
  const restartedWorker = await page.workerTarget();
  assert.ok(restartedWorker);
  assert.notEqual(restartedWorker, removedWorker);
  assert.deepEqual(site.requests, [listPath, `${listPath}?page=2`, ...ids.map(detailPath)]);
  const rows = await getExport(completed.id);
  assert.deepEqual(rows.map((row) => row.商品编号), [...ids, ...ids]);
  assert.deepEqual(rows.slice(0, 3).map((row) => row.商品链接), ids.map((id) => site.origin + detailPath(id)));
  assert.deepEqual(rows.slice(3).map((row) => row.挂牌价格), ids.map((id) => prices[id]));
  assert.deepEqual(rows.slice(3).map((row) => row.皮肤清单完整), [true, true, true]);
  assert.equal(rows[3].珍品无双, 0);
  assert.equal(rows[3].分类数量来源.珍品无双, '商品标题');
  assert.equal(rows[3].珍品传说, 0);
  assert.equal(rows[3].分类数量来源.珍品传说, '资产区');
  assert.equal(await page.evaluate(`chrome.tabs.get(${midway.tabId}).then(() => true, () => false)`), false);
  assert.equal(await page.evaluate(`chrome.tabs.query({active:true,windowId:${current.id}}).then(tabs=>tabs[0].id)`), original.id);
  assert.deepEqual(await readFocus(), initialFocus);
  assert.deepEqual(await page.evaluate('collectionFocusEvents'), []);
  console.log('通过后台两页列表、跨页去重、详情串行及 Worker 回收后恢复。原活动标签、焦点和可见性未发生变化。');

  site.requests.length = 0;
  site.setBehavior('invalid_detail');
  const invalid = await start();
  const failed = await expectTask((task) => task.state === 'paused', 'mismatched detail pauses the task');
  assert.equal(failed.id, invalid.id);
  assert.equal(failed.reason, 'detail_failed');
  assert.equal(failed.progress.failedItemId, 'B002');
  assert.equal(failed.progress.pending, 2);
  assert.deepEqual((await getExport(failed.id)).map((row) => row.商品编号), [...ids, 'A001']);
  assert.equal(site.requests.includes(detailPath('C003')), false);

  site.setBehavior('normal');
  const resume = await send('resume', { taskId: failed.id });
  assert.equal(resume.ok, true, JSON.stringify(resume));
  await browser.interceptTaskPage(resume.task.id, site.origin, site.response);
  const recovered = await expectTask((task) => task.state === 'completed', 'failed detail and remaining item are recovered');
  assert.equal(recovered.id, failed.id);
  assert.equal(recovered.progress.pending, 0);
  assert.equal(site.requests.filter((request) => request === detailPath('A001')).length, 1);
  assert.equal(site.requests.filter((request) => request === detailPath('B002')).length, 2);
  assert.equal(site.requests.filter((request) => request === detailPath('C003')).length, 1);
  console.log('通过详情编号错误后保留失败项和待处理项，显式恢复后完成剩余详情。');

  site.requests.length = 0;
  site.setBehavior('challenge');
  const challenged = await start();
  const blocked = await expectTask((task) => task.state === 'paused', 'challenge is detected');
  assert.equal(blocked.id, challenged.id);
  assert.equal(blocked.reason, 'verification_required');
  assert.equal(blocked.progress.pending, 2);
  assert.deepEqual((await getExport(blocked.id)).map((row) => row.商品编号), [...ids, 'A001']);
  assert.deepEqual(site.requests, [listPath, `${listPath}?page=2`, detailPath('A001'), detailPath('B002')]);
  assert.deepEqual(await page.evaluate('collectionFocusEvents'), []);
  console.log('通过模拟验证提示立即暂停，保留结果和待处理项。');

  assert.equal((await send('finish', { taskId: blocked.id })).task.state, 'completed');
  for (const [behavior, reason] of [['login', 'login_required'], ['access', 'access_restricted']]) {
    site.requests.length = 0;
    site.setBehavior(behavior);
    const started = await start();
    const paused = await expectTask((task) => task.state === 'paused', `${reason} is detected`);
    assert.equal(paused.id, started.id);
    assert.equal(paused.reason, reason);
    assert.deepEqual(site.requests, [listPath, `${listPath}?page=2`, detailPath('A001'), detailPath('B002')]);
    assert.equal((await send('finish', { taskId: paused.id })).task.state, 'completed');
  }
  console.log('通过模拟登录失效和 HTTP 429 限制提示立即暂停。');

  site.requests.length = 0;
  site.setBehavior('normal');
  const limited = await start({ maxPages: 1 });
  const limitedResult = await expectTask((task) => task.state === 'completed', 'the configured page limit is respected');
  assert.equal(limitedResult.id, limited.id);
  assert.equal(limitedResult.progress.stopReason, 'page_limit');
  assert.deepEqual(site.requests, [listPath, detailPath('A001'), detailPath('B002')]);
  console.log('通过列表页数上限，读完范围内详情后结束。');

  site.requests.length = 0;
  site.setBehavior('page2_login');
  const listPaused = await start();
  const checkpoint = await expectTask((task) => task.state === 'paused', 'second page login interruption');
  assert.equal(checkpoint.id, listPaused.id);
  assert.equal(checkpoint.reason, 'login_required');
  assert.equal(checkpoint.progress.pages, 1);
  assert.deepEqual(site.requests, [listPath, `${listPath}?page=2`]);
  site.setBehavior('normal');
  const listResume = await send('resume', { taskId: checkpoint.id });
  assert.equal(listResume.ok, true, JSON.stringify(listResume));
  await browser.interceptTaskPage(listResume.task.id, site.origin, site.response);
  const resumedList = await expectTask((task) => task.state === 'completed', 'next-page checkpoint resumes directly');
  assert.equal(resumedList.id, listPaused.id);
  assert.equal(resumedList.progress.pages, 2);
  assert.equal(resumedList.progress.items, 3);
  assert.deepEqual(site.requests, [listPath, `${listPath}?page=2`, `${listPath}?page=2`, ...ids.map(detailPath)]);
  console.log('通过第二页登录中断后从已保存的页面继续，第一页未重复读取。');

  site.requests.length = 0;
  site.setBehavior('spa');
  const spa = await start();
  const spaResult = await expectTask((task) => task.state === 'completed', 'in-page pagination completes');
  assert.equal(spaResult.id, spa.id);
  assert.equal(spaResult.progress.pages, 2);
  assert.equal(spaResult.progress.done, 3);
  assert.deepEqual(site.requests, [listPath, ...ids.map(detailPath)]);
  assert.deepEqual(await page.evaluate('collectionFocusEvents'), []);
  console.log('通过模拟单页应用的下一页按钮，等异步更新完成后去重并读取详情。');

  site.requests.length = 0;
  site.setBehavior('full_list');
  const fullList = await start({ maxPages: null, maxItems: null });
  const fullResult = await expectTask((task) => task.state === 'completed', 'full list reaches the actual last page', 45_000);
  assert.equal(fullResult.id, fullList.id);
  assert.equal(fullResult.progress.pages, 21);
  assert.equal(fullResult.progress.stopReason, 'list_end');
  assert.equal(fullResult.progress.items, 3);
  assert.deepEqual(site.requests, [listPath,
    ...Array.from({ length: 20 }, (_, index) => `${listPath}?page=${index + 2}`), ...ids.map(detailPath)]);
  const fullRows = await getExport(fullResult.id);
  assert.deepEqual(fullRows.slice(3).map((row) => row.皮肤清单完整), [true, false, true]);
  assert.deepEqual(fullRows[4].皮肤明细[0].名称, ['本地模拟皮肤', '本地模拟皮肤']);
  console.log('通过超过 20 页的完整分页和商品去重，自动打开异步皮肤区，重名证据保留且不标为完整。');
}

await withCollectionFixture(run);
