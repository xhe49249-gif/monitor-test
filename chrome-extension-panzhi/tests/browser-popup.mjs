import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { openFixtureBrowser } from './browser-driver.mjs';

const extensionDirectory = fileURLToPath(new URL('../', import.meta.url));
const browser = await openFixtureBrowser({ extensionDirectory });
try {
  await browser.evaluate(`${browser.baseUrl}/tests/fixtures/list.html`, 'true');
  const popup = await browser.openExtensionPopup();
  const result = await popup.evaluate(`(async () => {
    const status = document.querySelector('#status');
    for (let attempt = 0; attempt < 50 && status.textContent === '正在检查当前页面…'; attempt += 1) {
      await new Promise(resolve => setTimeout(resolve, 100));
    }
    const json = document.querySelector('#json-preview').value;
    return {
      status: status.textContent,
      rows: document.querySelector('#item-rows').rows.length,
      json,
      filename: document.querySelector('#export-button').download,
    };
  })()`);
  assert.match(result.status, /已读取 5 条商品.*去除 1 条重复商品.*2 条未展示商品编号/);
  assert.equal(result.rows, 5);
  assert.equal(JSON.parse(result.json).length, 5);
  assert.equal(result.filename, 'panzhi-b1-list.json');
  const downloaded = await popup.download(result.filename, "document.querySelector('#export-button').click()");
  assert.equal(downloaded, result.json);
  console.log('通过 Chrome 扩展按钮授权、弹窗读取、JSON 预览及文件导出');
} finally {
  await browser.close();
}
