# 闲鱼智能监控系统

[中文] ｜ [English](README_EN.md)

基于 Playwright 和 Python 关键词规则 的闲鱼多任务实时监控，提供完整的 Web 管理界面。

## 核心特性

- **Web 可视化管理**: 任务管理、账号管理、运行日志、结果浏览
- **多任务并发**: 独立配置关键词、价格、筛选条件和调度
- **高级筛选**: 包邮、新发布时间范围、省/市/区三级区域筛选
- **即时通知**: 支持 ntfy.sh、企业微信、Bark、Telegram、Webhook等多渠道
- **定时调度**: 支持 Cron 配置周期性任务
- **账号与代理轮换**: 多账号管理、任务绑定账号、代理池轮换与失败重试
- **Docker 部署**: 一键容器化部署

## 截图

![监控概览](static/img.png)
![任务管理](static/img_1.png)
![结果查看](static/img_2.png)
![通知推送](static/img_3.png)

## 🐳 Docker 部署（推荐）

```bash
git clone https://github.com/Usagi-org/ai-goofish-monitor && cd ai-goofish-monitor
cp .env.example .env
vim .env # 填写相关配置项
docker compose up --build -d
docker compose logs -f app
docker compose down
```

- 默认 Web UI 地址：`http://127.0.0.1:8000`
- Docker 镜像已内置 Chromium，无需宿主机额外安装浏览器。
- 更新本地构建使用 `docker compose up --build -d`。Compose 在主机侧仅绑定本机地址。
- `SERVER_HOST` 默认为 `127.0.0.1`，Compose 通过同一个 `SERVER_PORT` 映射宿主机和容器端口。
- `docker-compose.yaml` 默认会把 SQLite 主库挂载到 `./data:/app/data`，数据库文件默认为 `data/app.sqlite3`
- 目前默认持久化这些目录：
    - `data/`  SQLite 主存储（任务、结果、价格历史）
    - `state/`  登录状态 cookie 文件
    - `logs/`  运行日志
    - `images/`  商品图片与任务临时图片目录
    - `config.json`、`jsonl/`、`price_history/`  首次升级到 SQLite 时用于兼容导入的旧数据源

### 数据存储与迁移

- 当前在线主存储为 SQLite，默认路径 `data/app.sqlite3`
- 可通过环境变量 `APP_DATABASE_FILE` 自定义数据库路径；Docker 默认设置为 `/app/data/app.sqlite3`
- 应用启动时会自动建库建表，并尝试从旧的 `config.json`、`jsonl/`、`price_history/` 导入一次历史数据
- 首次升级完成并确认 `data/app.sqlite3` 中数据正确后，可视部署方式决定是否继续保留旧的 `config.json`、`jsonl/`、`price_history/` 挂载

- 升级前停止服务并备份 `data/`。启动时在原库内迁移任务表，保留任务 ID、结果和价格历史。旧模型任务停用，填写关键词规则后可重新启用。

### 最少配置

| 变量 | 说明 | 必填 |
|------|------|------|
| `WEB_USERNAME` / `WEB_PASSWORD` | Web UI 登录账号密码，默认 `admin/admin123` | 否 |

其余配置见下方“配置说明”。


### 第一次使用

1. 打开默认 Web UI `http://127.0.0.1:8000` 并登录。
2. 进入“闲鱼账号管理”，使用 [Chrome 扩展](https://chromewebstore.google.com/detail/xianyu-login-state-extrac/eidlpfjiodpigmfcahkmlenhppfklcoa) 导出并粘贴闲鱼登录态 JSON。
3. 登录态文件会保存到 `state/` 目录，例如 `state/acc_1.json`。
4. 回到“任务管理”，创建任务并绑定账号后即可运行。

### 创建第一个任务

- 填写搜索关键词与关键词规则即可创建任务。
- `区域筛选`：已改为省 / 市 / 区三级选择器，数据基于闲鱼页面抓取快照内置。



## 用户使用说明

<details>
<summary>点击展开 Web UI 功能说明</summary>

### 任务管理

- 支持关键词规则、价格范围、新发布范围、区域筛选、账号绑定、定时规则。
- 区域筛选会显著缩小结果集，默认留空。

### 账号管理

- 支持导入、更新、删除闲鱼账号登录态。
- 每个任务可指定账号，也可不绑定并交给系统自动选择。

### 王者荣耀账号商品与监控方案

- “王者荣耀账号”支持手动录入及导入本地 UTF-8 CSV 或 JSON。导入使用 API 字段名，平台可填写 `xianyu`、`panzhi`、`pangxie`。相同平台和商品 ID 的导入更新同一条商品，并保留历史观测及导入内容。
- JSON 可以提供一条商品或商品数组。CSV 的表头对应相同字段，`skins` 单元格填写 JSON 数组。单次导入最多 1000 行、2 MB。通过校验的行会保存，报告列出错误行及原因。
- 空字段或 JSON `null` 表示未知。`0` 是明确的数量或价格。`skins_complete` 仅在确认提供完整皮肤清单时填写 `true`，部分清单缺少某款皮肤会保留未知。
- 在“筛选方案”添加 AND、OR、排除条件及具体规则，设置未知处理方式。方案可独立保存，也可绑定现有任务。选择方案后对本地账号商品执行评估，查看结果、规则版本和原因。

```csv
platform,platform_item_id,title,price,server,os,skin_count,skins,skins_complete
panzhi,demo-001,离线样本,,qq,android,0,[],true
```

账号评估使用本地录入或导入的数据，现有闲鱼任务继续使用原先的调度和关键词流程。

### 结果查看与运行日志

- 结果页和导出功能现在从 SQLite 查询，不再直接扫描 `jsonl` 文件。
- 日志页按任务展示运行过程，便于排查登录态失效和运行异常。

### 系统设置

- 可查看系统状态、管理通知渠道和调整轮换配置。

</details>

## 盼之扩展入库和服务核对

正式库的默认位置是项目根目录下的 `data/app.sqlite3`。启动正式或验收实例前，使用 `APP_DATABASE_FILE` 选择数据库，并在 `APP_EXPECTED_DATABASE_FILE` 中指定预期绝对路径。实际路径不一致时，API 会在初始化 SQLite 前停止。临时验收应指定独立目录、SQLite 文件和端口。

`GET /health` 检查 SQLite 连接、实际路径与账号表是否可读，返回运行模式及 `database.id`。该标识是解析后绝对路径经过平台大小写规范化后的 SHA-256 摘要。启动日志会列出数据库绝对路径和工作目录。检查正式库时可设置 `APP_RUNTIME_MODE=inspection`，该模式只开放健康检查，通过只读连接核对 SQLite，且不启动采集调度或通知投递。

Windows 日常服务可用 PowerShell 7 运行 `start-panzhi-service.ps1`。它使用工作区 `.venv`，将正式 SQLite 固定在 `data/app.sqlite3`，监听 `127.0.0.1:8003`，并以暂停状态启动采集调度和 Bark 投递。扩展专用令牌以 Windows 当前用户 DPAPI 加密保存在本地 `state/`，重启沿用同一令牌。

扩展通过 `GET /api/collectors/panzhi/connection` 验证专用 Bearer 令牌和 `X-Panzhi-Database-Id`。通过返回 `204`，只读取运行状态。列表与详情观测分别通过 `POST /api/collectors/panzhi/observations` 提交。令牌由 `PANZHI_EXTENSION_INGEST_TOKEN` 配置，独立于管理账号和盼之登录凭据。请为不同实例分别配置随机令牌。业务数据由 API 接收，通过平台与商品编号定位挂牌。

账号监控的 Bark 投递可通过管理界面独立暂停。需在 worker 启动前保证暂停时，可设置 `APP_BARK_START_PAUSED=1`，服务会先把暂停状态写入 SQLite 再启动 worker。`GET /api/account-notifications/delivery` 返回暂停状态和已放行的在途数量。`paused=true` 且 `in_flight=0` 时，新事件仍可生成并留在 SQLite 队列，worker 不会领单。若暂停前已有 HTTP 请求，需等待其结束。恢复需要用户明确操作，暂停状态不会因服务重启而清除。

## 盼之 A2 一次性采集

### 平台授权记录

项目使用者于 **2026-12-02（北京时间）** 补充转述，盼之官方客服答复称，个人学习用途允许使用 Playwright 自动访问商品列表和详情、定时采集，以及将商品数据保存到本地数据库。使用者转述客服表示没有频率限制。

上述日期为转述记录日期，实际客服沟通日期尚未提供，聊天记录待补充作为依据。数据留存期限、对外分享、商业使用及其他二次使用范围尚待确认。本项目的 A2 执行限制见下节。

### 本轮执行限制与操作

本项目为 A2 设置的上限是盼之王者荣耀商品按发布时间降序排列的首屏，最多读取 10 件商品详情。列表保持在首屏，每件详情只尝试一次。采集阶段遇到验证码、访问限制、登录失效、页面异常或任何商品详情读取失败或解析失败时，立即结束本轮。自动调度和真实 Bark 通知保持关闭，现有账号浏览器会话、数据库历史和常规采集断点均保留。

本次开发阶段使用模拟浏览器和临时 SQLite 进行离线验证。真实运行经单独确认后，从项目根目录的交互式终端运行下列命令，其中路径须替换为目标数据库和可读取的 SQLite 备份的绝对路径。

```powershell
python -m src.services.panzhi_a2 --database "<正式库绝对路径>" --backup "<备份绝对路径>"
```

1. 默认在打开的盼之官方浏览器窗口中手动完成账号登录，执行器复用该数据库对应的盼之账号会话。
2. 终端确认登录成功后会显示本轮随机码，并停在采集开始前。明确同意本轮访问时，在同一个终端输入 `START A2 <随机码>`，以显示的随机码替换占位符。

仅在显式添加 `--auto-login` 时，执行器才会从项目根目录的 `.env` 读取 `PANZHI_USERNAME` 和 `PANZHI_PASSWORD`，并最多提交一次盼之官方密码登录表单。遇到安全验证时暂停自动登录，保留官方窗口供用户查看，遵循官方验证流程。确认登录成功后，执行器仍显示随机码并等待人工确认。

## 开发者开发

### 环境要求

- Python 3.11+
- Node.js + npm（本地验证 `Node v20.18.3` 可完成前端构建）
- Playwright CLI 与 Chromium，首次运行前建议执行 `python3 -m pip install playwright && python3 -m playwright install chromium`
- Chrome / Edge 浏览器（Linux 环境也可使用 Chromium；`start.sh` 会先检查浏览器是否存在）

```bash
git clone https://github.com/Usagi-org/ai-goofish-monitor
cd ai-goofish-monitor
cp .env.example .env
```

### 一键启动

```bash
chmod +x start.sh
./start.sh
```

`start.sh` 会先检查 Playwright CLI 和浏览器前置条件；在前置条件满足后自动安装项目依赖、构建前端、复制构建产物并启动后端。

### 手动启动

```bash
# 后端
python -m src.app
# 或
uvicorn src.app:app --host 127.0.0.1 --port 8000 --reload

# 前端
cd web-ui
npm install
npm run dev
```

- FastAPI 启动时会自动初始化 SQLite，并在首次启动时尝试导入旧的 `config.json/jsonl/price_history`
- `spider_v2.py` 默认从 SQLite 读取任务；只有显式传入 `--config <path>` 时才会走 JSON 配置兼容模式
- 默认数据库路径为 `data/app.sqlite3`
- Vite 开发服务器会将 `/api`、`/auth`、`/ws` 代理到 `http://127.0.0.1:8000`。
- `npm run build` 先生成 `web-ui/dist/`，`start.sh` 再复制到仓库根目录 `dist/`。
- FastAPI 负责提供根目录 `dist/index.html` 和 `dist/assets/`。
- `./start.sh` 默认输出访问地址 `http://localhost:8000` 和 API 文档 `http://localhost:8000/docs`。

### 测试与校验

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 pytest
cd web-ui && npm run build
```

### 任务创建 API

<details>
<summary>点击展开 API 行为说明</summary>

- `POST /api/tasks/` 创建任务，`PATCH /api/tasks/{task_id}` 编辑任务。
- `POST /auth/status` 建立会话，`GET /auth/status` 查询会话，`POST /auth/logout` 注销。

</details>

## 配置说明

<details>
<summary>点击展开常用配置项</summary>

### Web 与运行时

- `RUN_HEADLESS`：是否以无头模式运行爬虫；Docker 中应保持 `true`。
- `SERVER_PORT`：后端监听端口，默认 `8000`。
- `LOGIN_IS_EDGE`：本地环境可切换为 Edge 内核；Docker 镜像未内置 Edge，容器内会固定使用 Chromium。
- `PCURL_TO_MOBILE`：是否将 PC 商品链接转换为移动端链接。

### 通知

- `NTFY_TOPIC_URL`
- `GOTIFY_URL` / `GOTIFY_TOKEN`
- `BARK_URL`
- `WX_BOT_URL`
- `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` / `TELEGRAM_API_BASE_URL`
- `WEBHOOK_*`

### 代理轮换与失败保护

- `PROXY_ROTATION_ENABLED`
- `PROXY_ROTATION_MODE`
- `PROXY_POOL`
- `PROXY_ROTATION_RETRY_LIMIT`
- `PROXY_BLACKLIST_TTL`
- `TASK_FAILURE_THRESHOLD`
- `TASK_FAILURE_PAUSE_SECONDS`
- `TASK_FAILURE_GUARD_PATH`

完整示例见 `.env.example`。

</details>

## Web 界面认证

<details>
<summary>点击展开认证说明</summary>

- Web UI 当前使用登录页收集账号密码，并通过 `POST /auth/status` 校验。
- 登录状态保存在本机 SQLite 数据库中，浏览器通过 HttpOnly Cookie 保持登录。正常使用时会自动续期，关闭浏览器或重启应用后仍然有效。主动退出、清除网站数据或更改管理账号密码后需要重新登录。
- 默认账号密码为 `admin/admin123`，生产环境请务必修改。

</details>

## 🚀 工作流程

下图描述了单个监控任务从启动到完成的核心处理逻辑。主服务运行于 `src.app`，按用户操作或定时调度启动一个或多个任务进程。

手动或定时触发后，应用按任务 ID 启动子进程。采集结果和价格快照写入 SQLite，关键词命中后可通知已配置渠道。

## 常见问题

<details>
<summary>点击展开常见问题</summary>

### 区域筛选为什么默认建议留空？

区域筛选会显著减少搜索结果，适合明确只看某个区域的场景。若你先验证整体市场，建议先不填。

### 本地页面打开后提示前端构建产物不存在？

说明根目录 `dist/` 缺失。可直接执行 `./start.sh`，或先在 `web-ui/` 里执行 `npm run build`，再确认构建产物已复制到仓库根目录。

### `./start.sh` 为什么提示缺少 Playwright 或浏览器？

这是脚本的前置检查。请先安装 Playwright CLI 与 Chromium，并确保系统中可用 Chrome / Edge（Linux 环境也可用 Chromium），然后重新执行 `./start.sh`。

</details>



## 致谢

<details>
<summary>点击展开致谢内容</summary>

本项目在开发过程中参考了以下优秀项目，特此感谢：

- [superboyyy/xianyu_spider](https://github.com/superboyyy/xianyu_spider)

以及感谢LinuxDo相关人员的脚本贡献

- [@jooooody](https://linux.do/u/jooooody/summary)

以及感谢 [LinuxDo](https://linux.do/) 社区。

以及感谢 ClaudeCode/Gemini/Codex 等模型工具，解放双手 体验Vibe Coding的快乐。

</details>


## 注意事项

<details>
<summary>点击展开注意事项详情</summary>

- 请遵守闲鱼的用户协议和robots.txt规则，不要进行过于频繁的请求，以免对服务器造成负担或导致账号被限制。
- 本项目仅供学习和技术研究使用，请勿用于非法用途。
- 本项目采用 [MIT 许可证](LICENSE) 发布，按"现状"提供，不提供任何形式的担保。
- 项目作者及贡献者不对因使用本软件而导致的任何直接、间接、附带或特殊的损害或损失承担责任。
- 如需了解更多详细信息，请查看 [免责声明](DISCLAIMER.md) 文件。

</details>

## Star History

[![Star History Chart](https://api.star-history.com/svg?repos=Usagi-org/ai-goofish-monitor&type=Date)](https://www.star-history.com/#Usagi-org/ai-goofish-monitor&Date)

![Alt](https://repobeats.axiom.co/api/embed/b40d8a112271b4bddabadd8fe2635be3c1aa28a3.svg "Repobeats analytics image")
