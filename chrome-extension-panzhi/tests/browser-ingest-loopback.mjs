import assert from 'node:assert/strict';
import { readFile, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { waitFor, withCollectionFixture } from './collection-fixtures.mjs';

const port = Number(process.env.PANZHI_E2E_PORT);
const databaseId = process.env.PANZHI_E2E_DATABASE_ID ?? '';
const token = process.env.PANZHI_E2E_TOKEN ?? '';
assert.ok(Number.isInteger(port) && port >= 49152 && port <= 65535, 'Use a temporary FastAPI server at an ephemeral IPv4 loopback port.');
assert.match(databaseId, /^[0-9a-f]{64}$/);
assert.ok(/^[\x21-\x7E]{32,256}$/.test(token), 'Supply only the temporary database ingress token.');

async function run(browser, site) {
  await browser.evaluate(`${browser.baseUrl}/tests/fixtures/list.html`, 'true');
  const page = await browser.openExtensionPage();
  const send = (action, fields = {}) => page.evaluate(`chrome.runtime.sendMessage(${JSON.stringify({
    type: `background-task:${action}`, ...fields,
  })})`);
  const configured = await send('ingest-configure', { port, databaseId, token });
  assert.equal(configured.ok, true, configured.error);
  assert.equal(configured.ingest.enabled, false);
  assert.equal((await send('ingest-enable')).ingest.enabled, true);

  const started = await send('start', { mode: 'collection', maxPages: 1, maxItems: 2 });
  assert.equal(started.ok, true, started.error);
  await browser.interceptTaskPage(started.task.id, site.origin, site.response);
  await waitFor(async () => {
    const { task } = await send('status');
    assert.notEqual(task.state, 'paused', JSON.stringify(task));
    return task.state === 'completed' && task.progress.done === 2;
  }, 'headless browser to collect two fixture details');
  await waitFor(async () => {
    const { ingest } = await send('ingest-status');
    assert.equal(ingest.error, null, `Loopback delivery failed: ${ingest.error}`);
    return ingest.pending === 0;
  }, 'actual loopback FastAPI to acknowledge four observations');
  console.log('通过无头 Chrome 将本地两条列表与两条详情自动提交到指定临时库 FastAPI。');
}

await withCollectionFixture(run, {
  allowLoopback: true,
  async prepareExtension(directory, fixtureOrigin) {
    const file = join(directory, 'ingest-task.js');
    const source = await readFile(file, 'utf8');
    const entry = 'stage: observation.stage, record,';
    assert.ok(source.includes(entry));
    // The fixture DOM has local URLs. Only restore the canonical link in the request data.
    const testEntry = `stage: observation.stage, record: {
      ...record,
      ...(record.商品链接 && {商品链接: record.商品链接.replace(${JSON.stringify(fixtureOrigin)}, "https://www.pzds.com")}),
    },`;
    await writeFile(file, source.replace(entry, testEntry));
  },
});
