import assert from 'node:assert/strict';
import { mkdtemp, readFile, readdir, realpath, rm, writeFile } from 'node:fs/promises';
import { basename, dirname, join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import { openFixtureBrowser } from './browser-driver.mjs';

const extensionDirectory = fileURLToPath(new URL('../', import.meta.url));
const workspace = await realpath(fileURLToPath(new URL('../../', import.meta.url)));
const officialOrigin = 'https://www.pzds.com';
const fixtureOrigin = 'http://127.0.0.1:4174';
export const ids = ['A001', 'B002', 'C003'];
export const prices = { A001: '120.00', B002: '180.00', C003: '200.00' };
export const listPath = '/goodsList/7/6';
export const detailPath = (itemId) => `/goodsDetails/${itemId}/6`;

async function loadMockSite() {
  const readFixture = (name) => readFile(new URL(`fixtures/${name}`, import.meta.url), 'utf8');
  const [firstPage, secondPage, detailTemplate, challenge, spaPage] = await Promise.all([
    readFixture('collection-list-1.html'), readFixture('collection-list-2.html'),
    readFixture('collection-detail.html'), readFixture('collection-challenge.html'), readFixture('collection-list-spa.html'),
  ]);
  const requests = [];
  const responsesWaiting = new Map();
  let behavior = 'normal';

  function response(url) {
    const respond = (body, status = 200) => ({ body, status });
    assert.equal(url.origin, fixtureOrigin);
    if (url.pathname === '/favicon.ico') return respond('', 204);
    requests.push(url.pathname + url.search);
    if (url.pathname === listPath) {
      if (behavior === 'spa') return respond(spaPage);
      const page = Number(url.searchParams.get('page') ?? 1);
      if (behavior === 'page2_login' && page === 2) {
        return respond(challenge.replace('请完成安全验证', '请先登录'));
      }
      if (behavior === 'full_list' && page > 1 && page < 21) {
        return respond(secondPage.replace('<p>已经到底了</p>',
          `<div class="el-pagination"><a href="${listPath}?page=${page + 1}">下一页</a></div>`));
      }
      if (behavior === 'full_list' && page === 21) return respond(secondPage);
      return respond(url.searchParams.get('page') === '2' ? secondPage : firstPage);
    }

    const itemId = ids.find((id) => url.pathname === detailPath(id));
    if (!itemId) return respond('unexpected local request', 404);
    if (itemId === 'B002' && behavior === 'challenge') return respond(challenge);
    if (itemId === 'B002' && behavior === 'login') return respond(challenge.replace('请完成安全验证', '请先登录'));
    if (itemId === 'B002' && behavior === 'access') return respond(challenge.replace('请完成安全验证', 'HTTP ERROR 429'), 429);
    if (itemId === 'B002' && behavior === 'invalid_detail') {
      return respond(detailTemplate.replaceAll('{{ITEM_ID}}', 'WRONG_ID').replace('{{PRICE}}', prices[itemId]));
    }
    let body = detailTemplate.replaceAll('{{ITEM_ID}}', itemId).replace('{{PRICE}}', prices[itemId]);
    if (behavior === 'full_list') {
      if (itemId === 'A001') {
        body = body.replace('<span class="name active">皮肤</span>',
          '<button class="name" id="show-skins">皮肤</button>');
        body += `<script>
          const showSkins = document.querySelector("#show-skins");
          showSkins.addEventListener("click", () => setTimeout(() => showSkins.classList.add("active"), 350));
        </script>`;
      }
      if (itemId === 'B002') {
        const name = '<div class="scroll-item_name">本地模拟皮肤</div>';
        body = body.replace('皮肤数量 1', '皮肤数量 2').replace('1/2', '2/2').replace(name, name + name);
      }
    }
    if (itemId === 'B002' && behavior === 'hold_detail') {
      return new Promise((resolve) => responsesWaiting.set(itemId, () => resolve(respond(body))));
    }
    return respond(body);
  }

  return {
    origin: fixtureOrigin,
    requests,
    response,
    setBehavior(next) { behavior = next; },
    release(itemId) {
      assert.ok(responsesWaiting.has(itemId), `No held response for ${itemId}`);
      responsesWaiting.get(itemId)();
      responsesWaiting.delete(itemId);
    },
  };
}

async function makeLocalExtension(target, origin) {
  const entries = await readdir(extensionDirectory, { withFileTypes: true });
  const hostPermission = 'http://127.0.0.1/*';
  const manifest = JSON.parse(await readFile(join(extensionDirectory, 'manifest.json'), 'utf8'));
  assert.deepEqual(manifest.optional_host_permissions, [`${officialOrigin}/*`, hostPermission]);
  assert.equal(manifest.host_permissions, undefined);
  assert.equal(manifest.permissions.includes('cookies'), false);
  assert.equal(manifest.permissions.includes('notifications'), false);
  for (const file of entries.filter((entry) => entry.isFile() && /\.(?:js|html|css)$/.test(entry.name))) {
    const source = await readFile(join(extensionDirectory, file.name), 'utf8');
    await writeFile(join(target, file.name), source.replaceAll(`${officialOrigin}/*`, hostPermission).replaceAll(officialOrigin, origin));
  }
  // Simulate the user's site grant without opening a browser permission dialog.
  delete manifest.optional_host_permissions;
  manifest.host_permissions = [hostPermission];
  await writeFile(join(target, 'manifest.json'), JSON.stringify(manifest));
}

export async function waitFor(check, description, timeout = 25_000, pollMs = 100) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const result = await check();
    if (result) return result;
    await delay(pollMs);
  }
  throw new Error(`Chrome did not reach the expected state: ${description}`);
}

export async function withCollectionFixture(run, { prepareExtension, allowLoopback = false } = {}) {
  const site = await loadMockSite();
  let testExtension;
  try {
    testExtension = await mkdtemp(join(workspace, '.panzhi-collection-test-'));
    await makeLocalExtension(testExtension, site.origin);
    if (prepareExtension) await prepareExtension(testExtension, site.origin);
    const browser = await openFixtureBrowser({ extensionDirectory: testExtension, allowLoopback });
    try {
      await run(browser, site);
    } finally {
      await browser.close();
    }
  } finally {
    if (testExtension && dirname(testExtension) === workspace && basename(testExtension).startsWith('.panzhi-collection-test-')) {
      await rm(testExtension, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
    }
  }
}
