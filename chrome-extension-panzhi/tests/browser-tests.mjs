import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { openFixtureBrowser } from './browser-driver.mjs';

const reader = await readFile(new URL('../listing-reader.js', import.meta.url), 'utf8');
const listingsPath = '/tests/fixtures/list.html';
const officialOrigin = 'https://www.pzds.com';

function check(name, verify) {
  verify();
  console.log(`通过 ${name}`);
}

async function run(browser) {
  function readFixture(path, setup = '', pageUrl) {
    const url = new URL(path, browser.baseUrl);
    return browser.evaluate(url.href, `(() => {
      ${reader}
      ${setup}
      return readPanzhiListings(document, ${JSON.stringify(pageUrl)});
    })()`);
  }

  const listings = await readFixture(listingsPath);
  if (process.argv.includes('--print-json')) {
    assert.equal(listings.status, 'ok');
    console.log(JSON.stringify(listings.items));
    return;
  }

  check('正常商品卡片与全部八个字段', () => {
    assert.equal(listings.status, 'ok');
    assert.equal(listings.items.length, 5);
    assert.deepEqual(listings.items[0], {
      商品编号: 'PZ001',
      商品标题: '荣耀典藏·王者账号',
      挂牌价格: '1234.50',
      商品链接: `${officialOrigin}/goodsDetails/PZ001/6`,
      商品图片: new URL('/tests/fixtures/card-image.png', browser.baseUrl).href,
      区服: 'qq',
      系统: 'android',
      皮肤数量: 120
    });
  });
  check('缺少价格保留 null，零皮肤数量保持为 0', () => {
    assert.equal(listings.items[1].商品编号, 'PZ002');
    assert.equal(listings.items[1].挂牌价格, null);
    assert.equal(listings.items[1].商品图片, null);
    assert.equal(listings.items[1].皮肤数量, 0);
  });
  check('缺少可见商品编号保留 null，分别保留两张卡片', () => {
    assert.equal(listings.missingIds, 2);
    assert.deepEqual(listings.items.slice(3), [
      {
        商品编号: null,
        商品标题: '无编号但可查看',
        挂牌价格: '88',
        商品链接: `${officialOrigin}/goodsDetails/PZ004/6`,
        商品图片: null,
        区服: null,
        系统: null,
        皮肤数量: null
      },
      {
        商品编号: null,
        商品标题: '无编号也无链接',
        挂牌价格: null,
        商品链接: null,
        商品图片: null,
        区服: null,
        系统: null,
        皮肤数量: null
      }
    ]);
  });
  check('重复编号去重，保留首次出现的商品', () => {
    assert.equal(listings.duplicates, 1);
    assert.deepEqual(listings.items.map((item) => item.商品编号), ['PZ001', 'PZ002', 'PZ003', null, null]);
  });
  check('识别 QQ、微信、安卓、苹果，接收组合区服标签', () => {
    assert.deepEqual(listings.items.slice(0, 3).map((item) => [item.区服, item.系统]), [
      ['qq', 'android'], ['wechat', 'ios'], ['qq', 'ios']
    ]);
  });
  check('跳过隐藏卡片和隐藏字段', () => {
    assert.equal(listings.items[2].皮肤数量, null);
    assert.equal(listings.items[4].商品编号, null);
    assert.equal(listings.items.some((item) => item.商品标题 === '隐藏商品'), false);
  });

  const empty = await readFixture('/tests/fixtures/empty.html');
  check('正常空列表', () => {
    assert.deepEqual(empty, { status: 'ok', items: [], duplicates: 0, missingIds: 0 });
  });

  const foreign = await readFixture('/tests/fixtures/foreign.html');
  check('非盼之模拟页面', () => {
    assert.deepEqual(foreign, { status: 'unsupported_page', items: [], duplicates: 0, missingIds: 0 });
  });

  const malformed = await readFixture('/tests/fixtures/malformed.html');
  check('模拟页结构异常', () => {
    assert.deepEqual(malformed, { status: 'unexpected_layout', items: [], duplicates: 0, missingIds: 0 });
  });

  const missingEmptyState = await readFixture('/tests/fixtures/empty.html', `
    document.querySelector('[data-panzhi-empty]').remove();
  `);
  check('没有卡片且缺少空态时报告结构异常', () => {
    assert.equal(missingEmptyState.status, 'unexpected_layout');
  });

  const nonLoopback = await readFixture(listingsPath, '', 'https://example.test/tests/fixtures/list.html');
  check('非本地页面无法借用离线页面标记', () => {
    assert.deepEqual(nonLoopback, { status: 'unsupported_page', items: [], duplicates: 0, missingIds: 0 });
  });

  const liveUrl = await readFixture(listingsPath, '', `${officialOrigin}/goodsList/7/6`);
  check('离线读取器拒绝正式列表地址', () => {
    assert.equal(liveUrl.status, 'unsupported_page');
  });

  const invalidLink = await readFixture(listingsPath, `
    document.querySelector('[data-field="link"]').setAttribute('href', 'javascript:void(0)');
  `);
  check('拒绝非商品链接', () => {
    assert.equal(invalidLink.items[0].商品链接, null);
  });
}

try {
  const browser = await openFixtureBrowser();
  try {
    await run(browser);
  } finally {
    await browser.close();
  }
} catch (error) {
  console.error(error);
  process.exitCode = error.code === 'CHROME_NOT_FOUND' ? 77 : 1;
}
