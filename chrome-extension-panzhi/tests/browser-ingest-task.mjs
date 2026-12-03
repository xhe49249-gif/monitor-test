import assert from 'node:assert/strict';
import { readFile, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { waitFor, withCollectionFixture } from './collection-fixtures.mjs';

const config = {
  port: 4175, databaseId: 'a'.repeat(64), token: 'fixture-private-token-for-local-api-only',
};

async function run(browser, site) {
  await browser.evaluate(`${browser.baseUrl}/tests/fixtures/list.html`, 'true');
  const page = await browser.openExtensionPage();
  const send = (action, fields = {}) => page.evaluate(`chrome.runtime.sendMessage(${JSON.stringify({
    type: `background-task:${action}`, ...fields,
  })})`);
  const readStorage = (key) => page.evaluate(`chrome.storage.local.get('${key}').then(items => items['${key}'])`);
  const readMock = () => readStorage('testIngestHttp');
  const readOutbox = () => readStorage('panzhiIngestOutbox');
  const setMockMode = (mode) => page.evaluate(`chrome.storage.local.get('testIngestHttp').then(({testIngestHttp}) =>
    chrome.storage.local.set({testIngestHttp: {...testIngestHttp, mode: ${JSON.stringify(mode)}}}))`);

  async function capture(maxItems) {
    const response = await send('start', { mode: 'collection', maxPages: 1, maxItems });
    assert.equal(response.ok, true, JSON.stringify(response));
    await browser.interceptTaskPage(response.task.id, site.origin, site.response);
    return waitFor(async () => {
      const { task } = await send('status');
      assert.notEqual(task.state, 'paused', JSON.stringify(task));
      return task.state === 'completed' && task;
    }, 'offline collection to complete');
  }

  assert.equal((await send('ingest-status')).ingest.enabled, false);
  await setMockMode('ready');
  const rejected = await send('ingest-configure', { ...config, token: 'invalid-fixture-token-for-local-rejection' });
  assert.equal(rejected.error, 'ingest_unauthorized');
  assert.equal(rejected.ingest.configured, false);
  const configured = await send('ingest-configure', config);
  assert.equal(configured.ok, true, JSON.stringify(configured));
  assert.equal(configured.ingest.databaseId, config.databaseId);
  assert.equal(configured.ingest.enabled, false);
  assert.ok(!JSON.stringify(configured).includes(config.token));
  assert.deepEqual((await readMock()).posts, []);
  assert.equal((await readMock()).probes, 1);
  assert.equal((await send('ingest-enable')).ingest.enabled, true);
  await setMockMode('mismatch');
  await capture(2);
  const queued = await waitFor(async () => {
    const status = (await send('ingest-status')).ingest;
    return status.pending === 4 && status.error === 'ingest_database_mismatch' && readOutbox();
  }, 'list and detail to queue for original database');
  assert.deepEqual(queued.items.map(({ stage, record }) => [stage, record.商品编号]), [
    ['list', 'A001'], ['list', 'B002'], ['detail', 'A001'], ['detail', 'B002'],
  ]);
  assert.deepEqual((await readMock()).posts, []);
  assert.equal((await send('ingest-configure', { ...config, databaseId: 'b'.repeat(64) })).error, 'ingest_destination_changed');
  assert.equal((await send('ingest-configure', { ...config, port: 4176 })).error, 'ingest_destination_changed');

  await setMockMode('inspection');
  await send('ingest-retry');
  await waitFor(async () => (await readOutbox())?.error === 'ingest_service_read_only', 'inspection service to block writes');
  assert.deepEqual((await readMock()).posts, []);
  console.log('通过后台列表与详情分阶段入队、数据库不符和只读检查模式阻止写入。');

  await setMockMode('lost_response');
  await send('ingest-retry');
  await waitFor(async () => {
    const outbox = await readOutbox();
    return outbox?.error === 'ingest_unreachable' && outbox.retryAt > Date.now();
  }, 'network failure and retry alarm to be durable');
  const failed = await readOutbox();
  assert.deepEqual(failed.items, queued.items);
  assert.deepEqual((await readMock()).posts, [queued.items[0]]);

  await setMockMode('ready');
  await page.evaluate(`chrome.storage.local.get('panzhiIngestOutbox').then(({panzhiIngestOutbox}) =>
    chrome.storage.local.set({panzhiIngestOutbox: {...panzhiIngestOutbox, retryAt: Date.now() - 1000}}))`);
  const oldWorker = await page.stopWorker();
  await page.evaluate("chrome.alarms.create('panzhi-ingest-outbox', {when: Date.now() + 100})");
  await waitFor(async () => (await readOutbox())?.items.length === 0, 'recovered worker to drain the queue');
  const newWorker = await page.workerTarget();
  assert.ok(newWorker && newWorker !== oldWorker);
  const recovered = await readMock();
  assert.deepEqual(recovered.posts, [queued.items[0], ...queued.items]);
  assert.deepEqual(recovered.stored, Object.fromEntries(queued.items.map((item) => [item.submission_id, item])));
  assert.equal((await readOutbox()).error, null);
  console.log('通过模拟请求已写入但响应丢失、Worker 回收后闹钟重试沿用提交 ID、按顺序清空队列。');

  await capture(1);
  await waitFor(async () => (await readMock()).posts.length === 7, 'a new run to submit a new pair of observations');
  const newPosts = (await readMock()).posts.slice(5);
  assert.deepEqual(newPosts.map(({ stage, record }) => [stage, record.商品编号]), [['list', 'A001'], ['detail', 'A001']]);
  for (const item of newPosts) assert.ok(!queued.items.some((previous) => previous.submission_id === item.submission_id));
  await waitFor(async () => (await readOutbox())?.items.length === 0, 'second run outbox to settle');
  assert.equal((await send('ingest-pause')).ingest.enabled, false);
  assert.equal((await send('ingest-status')).ingest.configured, true);
  await capture(1);
  const pausedItems = (await readOutbox()).items;
  assert.equal(pausedItems.length, 2);
  assert.equal((await readMock()).posts.length, 7);
  assert.equal(await page.evaluate("chrome.alarms.get('panzhi-ingest-outbox').then(Boolean)"), false);
  const stillPaused = await send('ingest-configure', { port: config.port, databaseId: config.databaseId });
  assert.equal(stillPaused.ingest.enabled, false);
  assert.deepEqual((await readOutbox()).items, pausedItems);
  assert.equal((await readMock()).posts.length, 7);
  assert.equal((await send('ingest-enable')).ingest.enabled, true);
  await waitFor(async () => (await readOutbox())?.items.length === 0, 'explicit resume to drain the retained queue');
  assert.deepEqual((await readMock()).posts.slice(7), pausedItems);
  console.log('通过新一轮观测、暂停继续入队、只读认证验证、显式恢复并提交原记录。');
}

await withCollectionFixture(run, {
  async prepareExtension(directory) {
    const mock = await readFile(new URL('fixtures/ingest-network-mock.js', import.meta.url), 'utf8');
    const background = join(directory, 'background-task.js');
    const source = await readFile(background, 'utf8');
    await writeFile(join(directory, 'ingest-network-mock.js'), mock);
    await writeFile(background, `importScripts('ingest-network-mock.js');\n${source}`);
  },
});
