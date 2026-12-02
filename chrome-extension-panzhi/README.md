# 盼之商品列表 B1

独立的 Chrome Manifest V3 离线原型。打开工具栏弹窗后，扩展读取当前本地模拟页的王者荣耀商品卡片，并提供结果、JSON 预览和本地导出。也可点击「读取当前页」重新读取。

## 安装和验收

1. 在 Chrome 打开 `chrome://extensions`，开启「开发者模式」，选择「加载已解压的扩展程序」，选中本目录 `chrome-extension-panzhi`。
2. 在仓库根目录用 Python 启动本地静态页面服务。

   ```powershell
   python -m http.server 8765 --bind 127.0.0.1 --directory chrome-extension-panzhi
   ```

3. 打开 [本地商品列表](http://127.0.0.1:8765/tests/fixtures/list.html)，点击浏览器工具栏里的「盼之商品列表」。应显示 5 条记录、1 条重复和 2 条缺编号。点击「导出 JSON」，预览与下载的 `panzhi-b1-list.json` 内容一致。
4. 可继续检查 [空列表](http://127.0.0.1:8765/tests/fixtures/empty.html)、[非盼之页面](http://127.0.0.1:8765/tests/fixtures/foreign.html) 和 [结构异常页](http://127.0.0.1:8765/tests/fixtures/malformed.html)。空列表可导出 `[]`，两种错误状态均隐藏导出。

B1 要求以 `http://127.0.0.1` 打开 `/tests/fixtures/*.html`，并检查页面的王者荣耀离线标记。商品链接作为纯文本写进 JSON，模拟页中的缩略图由本地服务提供。

## 权限

| 权限 | 用途 |
| --- | --- |
| `activeTab` | 用户通过工具栏打开弹窗时，临时授权访问当前标签页。 |
| `scripting` | 将列表读取函数注入当前标签页的隔离环境。 |

弹窗与内容读取使用 Chrome 自带的脚本调用和结果返回。JSON 通过 Blob 和浏览器下载链接保存。Manifest 只声明以上两项权限。

## 字段映射

| 导出字段 | JSON 类型及来源 | `PanzhiAdapter` 输出 |
| --- | --- | --- |
| `商品编号` | 字符串，取卡片展示的编号，保留前导零 | `platform_item_id` |
| `商品标题` | 字符串，取卡片标题 | `title` |
| `挂牌价格` | 十进制金额字符串，例如 `"1234.50"` | `price` |
| `商品链接` | 字符串，取当前卡片详情链接并保存为官方 HTTPS 商品路径 | `url` |
| `商品图片` | 字符串，取已加载且已展示的 HTTP(S) 缩略图 URL | 原始 JSON 保留，现有适配器暂无映射 |
| `区服` | `"qq"` 或 `"wechat"`，取卡片区服标签 | `server` |
| `系统` | `"android"` 或 `"ios"`，取系统标签或区服组合标签 | `os` |
| `皮肤数量` | 非负整数，取卡片展示的数量 | `skin_count` |

缺失字段导出为 `null`。同编号保留页面中的第一条，缺编号的卡片分别保留，供人工核对。导出为商品对象数组。有编号的对象可逐条传入 `PanzhiAdapter.normalize()`。缺编号时，现有适配器会拒绝归一化。

## 离线测试

在仓库根目录运行。浏览器测试使用 Node.js 和本机 Chrome，在临时浏览器目录中加载夹具。可通过 `PANZHI_CHROME_PATH` 指定 Chrome 或 Chromium 路径。

```powershell
node chrome-extension-panzhi/tests/browser-tests.mjs
node chrome-extension-panzhi/tests/browser-popup.mjs
python -m pytest tests/unit/test_panzhi_extension_b1.py
```

弹窗联测通过 Chrome 工具栏动作打开扩展，比较下载文件与 JSON 预览的内容。当前托管 Windows 环境的测试进程使用 `PANZHI_TEST_NO_SANDBOX=1` 启动独立浏览器，手动安装无需该设置。

Python 联测会把浏览器从本地 HTML 读出的 JSON 交给现有适配器，验证缺失字段和金额、区服、系统等转换结果。
