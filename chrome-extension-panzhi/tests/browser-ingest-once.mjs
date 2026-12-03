import assert from 'node:assert/strict';
import { readFile, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { detailPath, ids, listPath, waitFor, withCollectionFixture } from './collection-fixtures.mjs';

const config = { port: 4175, databaseId: 'a'.repeat(64), token: 'fixture-private-token-for-local-api-only' };
const readPairs = ({ posts }) => posts.map(({ stage, record }) => [stage, record.商品编号]);
const listPairs = ids.map((id) => ['list', id]);
const detailPairs = ids.map((id) => ['detail', id]);

async function prepareExtension(directory) {
  const mock = await readFile(new URL('fixtures/ingest-network-mock.js', import.meta.url), 'utf8');
  const background = join(directory, 'background-task.js');
  const source = await readFile(background, 'utf8');
  await writeFile(join(directory, 'ingest-network-mock.js'), mock);
  await writeFile(background, `importScripts('ingest-network-mock.js');\n${source}`);
}

async function exercise(browser, site) {
  await browser.evaluate(`${browser.baseUrl}/tests/fixtures/list.html`, 'true');
  const page = await browser.openExtensionPage();
  function send(action, fields = {}) {
    const message = { type: `background-task:${action}`, ...fields };
    return page.evaluate(`chrome.runtime.sendMessage(${JSON.stringify(message)})`);
  }
  function read(key) {
    return page.evaluate(`chrome.storage.local.get(${JSON.stringify(key)}).then(items => items[${JSON.stringify(key)}])`);
  }
  const mock = () => read('testIngestHttp');
  const outbox = () => read('panzhiIngestOutbox');
  function mode(value) {
    return page.evaluate(`chrome.storage.local.get('testIngestHttp').then(({testIngestHttp}) =>
      chrome.storage.local.set({testIngestHttp: {...testIngestHttp, mode: ${JSON.stringify(value)}}}))`);
  }
  function terminal(taskId, description) {
    return waitFor(async () => {
      const { task } = await send('status');
      return task?.id === taskId && ['completed', 'paused'].includes(task.state) && task;
    }, description);
  }
  // Keep the next-page link and include four unique IDs and a duplicate on page one.
  const extraCards = ['B002', 'C003', 'D004'].map((id) =>
    `<a href="${detailPath(id)}"><h4 class="title-text">模拟商品 ${id}</h4><div class="newGoodsList_box_pir">¥ 200.00</div></a>`,
  ).join('');
  async function start({ beforeDetail } = {}) {
    const response = await send('start-once');
    assert.equal(response.ok, true, JSON.stringify(response));
    assert.equal(response.task.trigger, 'once');
    await browser.interceptTaskPage(response.task.id, site.origin, async (url) => {
      const document = await site.response(url);
      if (url.pathname === listPath && !url.search) {
        return { ...document, body: document.body.replace(/<\/div>\s*(?=<div class="el-pagination">)/, `${extraCards}</div>\n`) };
      }
      if (beforeDetail && url.pathname.startsWith('/goodsDetails/')) await beforeDetail(url.pathname);
      return document;
    });
    return response.task;
  }
  const ingestActive = async () => (await send('ingest-status')).ingest.enabled;
  const hasIngestAlarm = () => page.evaluate("chrome.alarms.get('panzhi-ingest-outbox').then(Boolean)");

  await mode('ready');
  assert.equal((await send('start-once')).ok, false);
  assert.deepEqual(site.requests, []);
  assert.equal(await ingestActive(), false);
  const configured = await send('ingest-configure', config);
  assert.equal(configured.ok, true, JSON.stringify(configured));
  assert.equal(configured.ingest.enabled, false);
  assert.deepEqual((await mock()).posts, []);
  await mode('mismatch');
  assert.equal((await send('start-once')).error, 'ingest_database_mismatch');
  await mode('ready');

  const monitorEnabled = await send('monitor-enable', { intervalMinutes: 60 });
  assert.equal(monitorEnabled.monitor.state, 'enabled');
  assert.equal((await send('start-once')).ok, false);
  assert.equal((await send('monitor-disable')).monitor.state, 'disabled');
  assert.equal((await send('ingest-enable')).ingest.enabled, true);
  assert.equal((await send('start-once')).ok, false);
  assert.equal((await send('ingest-pause')).ingest.enabled, false);
  assert.deepEqual(site.requests, []);
  assert.deepEqual((await mock()).posts, []);

  const initialTab = await page.evaluate('chrome.tabs.query({active: true, lastFocusedWindow: true}).then(tabs => tabs[0].id)');
  const sentBeforeDetails = [];
  const running = await start({ async beforeDetail(path) { sentBeforeDetails.push([path, readPairs(await mock())]); } });
  assert.equal((await send('start-once')).ok, false);
  assert.equal((await send('monitor-enable', { intervalMinutes: 60 })).ok, false);
  assert.equal((await send('ingest-enable')).ok, false);
  const success = await terminal(running.id, 'completion of one-off local collection and delivery');
  assert.equal(success.state, 'completed', JSON.stringify(success));
  assert.deepEqual(site.requests, [listPath, ...ids.map(detailPath)]);
  assert.deepEqual(sentBeforeDetails, ids.map((id, index) => [detailPath(id), [...listPairs, ...detailPairs.slice(0, index)]]));
  assert.deepEqual(readPairs(await mock()), [...listPairs, ...detailPairs]);
  assert.equal(await page.evaluate(`chrome.tabs.get(${running.tabId}).then(() => true, () => false)`), false);
  assert.equal(await page.evaluate('chrome.tabs.query({active: true, lastFocusedWindow: true}).then(tabs => tabs[0].id)'), initialTab);
  assert.equal((await outbox()).items.length, 0);
  assert.equal(await ingestActive(), false);
  assert.equal(await hasIngestAlarm(), false);
  assert.equal((await send('monitor-status')).monitor.state, 'disabled');

  site.requests.length = 0;
  site.setBehavior('invalid_detail');
  const delivered = (await mock()).posts.length;
  const failedDetail = await terminal((await start()).id, 'first malformed detail suspends the one-off run');
  assert.equal(failedDetail.state, 'paused', JSON.stringify(failedDetail));
  assert.equal(failedDetail.reason, 'detail_failed');
  assert.deepEqual(site.requests, [listPath, detailPath('A001'), detailPath('B002')]);
  assert.deepEqual(readPairs(await mock()).slice(delivered), [...listPairs, ['detail', 'A001']]);
  assert.equal(await ingestActive(), false);
  assert.equal((await send('resume', { taskId: failedDetail.id })).ok, false);
  assert.equal((await send('finish', { taskId: failedDetail.id })).ok, true);

  site.requests.length = 0;
  site.setBehavior('hold_detail');
  const interrupted = await start();
  await waitFor(() => site.requests.includes(detailPath('B002')), 'second detail is held before Worker restart');
  const stagedBeforeRecycle = (await mock()).posts;
  const interruptedWorker = await page.stopWorker();
  const expired = await terminal(interrupted.id, 'a live one-off authorization expires when the Worker restarts');
  assert.equal(expired.state, 'paused', JSON.stringify(expired));
  assert.notEqual(await page.workerTarget(), interruptedWorker);
  site.release('B002');
  assert.deepEqual(site.requests, [listPath, detailPath('A001'), detailPath('B002')]);
  assert.deepEqual((await mock()).posts, stagedBeforeRecycle);
  assert.equal(await ingestActive(), false);
  assert.equal(await hasIngestAlarm(), false);
  assert.equal((await send('resume', { taskId: interrupted.id })).ok, false);
  assert.equal((await send('finish', { taskId: interrupted.id })).ok, true);

  site.requests.length = 0;
  site.setBehavior('normal');
  const beforeFailure = (await mock()).posts.length;
  await mode('lost_response');
  const failedTransmission = await terminal((await start()).id, 'lost response terminates one-off sending');
  assert.equal(failedTransmission.state, 'paused', JSON.stringify(failedTransmission));
  assert.deepEqual(site.requests, [listPath]);
  const mockAfterFailure = await mock();
  const unacknowledged = (await outbox()).items;
  assert.deepEqual(readPairs(mockAfterFailure).slice(beforeFailure), [['list', 'A001']]);
  assert.equal(unacknowledged.length, 3);
  assert.deepEqual(unacknowledged[0], mockAfterFailure.posts.at(-1));
  assert.equal(await ingestActive(), false);
  assert.equal(await hasIngestAlarm(), false);

  await mode('ready');
  const stoppedWorker = await page.stopWorker();
  const statusAfterRestart = await send('ingest-status');
  assert.equal(statusAfterRestart.ingest.enabled, false);
  assert.equal(statusAfterRestart.ingest.pending, 3);
  assert.notEqual(await page.workerTarget(), stoppedWorker);
  assert.equal((await send('resume', { taskId: failedTransmission.id })).ok, false);
  assert.equal((await send('finish', { taskId: failedTransmission.id })).ok, true);
  assert.equal((await send('start-once')).ok, false);
  assert.equal((await send('ingest-enable')).ok, false);
  assert.equal((await send('ingest-retry')).ok, false);
  assert.deepEqual((await outbox()).items, unacknowledged);
  assert.deepEqual((await mock()).posts, mockAfterFailure.posts);
  assert.deepEqual(site.requests, [listPath]);
  assert.equal(await hasIngestAlarm(), false);
  console.log('通过单轮三件上限、详情失败即停、丢失回执保留待提交记录和 Worker 重启后无重试。');
}

await withCollectionFixture(exercise, { prepareExtension });
