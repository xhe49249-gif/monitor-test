# 项目架构说明

本文档基于仓库当前源码整理，用于快速定位目录结构、核心模块、数据流、调用关系及常见开发任务入口。

---

## 一、总体架构与两大业务子系统

本项目是基于 **FastAPI + SQLite + Vue 3 (Vite)** 的单体全栈应用（后端入口 `src/app.py`），内部包含两条相互独立的业务主线：

1. **闲鱼关键词监控子系统**：以独立子进程运行 `spider_v2.py`（Playwright 抓取闲鱼搜索与详情），通过关键词规则过滤后写入 `result_items` / `price_snapshots` 表并推送多渠道通知。
2. **王者荣耀账号监控子系统（盼之 / 螃蟹双平台）**：以统一数据模型 `GameAccountPayload` 为核心，支持手工录入、离线批量导入与盼之网页自动化采集；数据入库后触发三值逻辑动态筛选引擎与版本化监控方案评估，并通过独立事件队列推送 Bark 通知。

后端代码分层遵循：`API (src/api/routes/)` → `Services (src/services/)` → `Domain (src/domain/)` → `Infrastructure (src/infrastructure/)`。

---

## 二、目录结构

```text
.
├── spider_v2.py                  # 闲鱼关键词爬虫 CLI 入口（ProcessService 拉起的子进程）
├── desktop_launcher.py           # 桌面启动器
├── start.sh / start-monitor.cmd  # Linux / Windows 启动脚本
├── data/
│   ├── app.sqlite3               # SQLite 唯一主数据库（可通过 APP_DATABASE_FILE 覆盖）
│   └── panzhi-browser/           # 盼之采集专用 Playwright 持久化浏览器目录
├── state/ / logs/ / static/      # 闲鱼登录态 JSON、运行日志、静态截图资源
├── chrome-extension/             # 闲鱼登录态提取 Chrome 扩展
├── dist/                         # 前端构建产物（由后端静态托管）
├── src/
│   ├── app.py                    # FastAPI 应用入口、lifespan 生命周期、全局调度与通知协程
│   ├── config.py / utils.py      # 爬虫运行时常量与工具函数
│   ├── scraper.py / parsers.py   # 闲鱼 Playwright 采集与响应 JSON 解析
│   ├── keyword_rule_engine.py    # 闲鱼关键词规则引擎
│   ├── rotation.py / failure_guard.py  # 代理/账号轮换与连续失败保护
│   ├── core/                     # cron_utils.py 等基础工具
│   ├── api/                      # auth.py、dependencies.py 及 routes/*（12 个路由模块）
│   ├── domain/                   # 领域模型（models/*）、仓储接口（repositories/*）、skin_catalog.py
│   ├── services/                 # 业务编排、规则评估、采集调度、进程管理、通知投递
│   └── infrastructure/
│       ├── adapters/             # 平台数据转换器与盼之页面采集器
│       ├── config/               # Pydantic 配置（settings.py、env_manager.py）
│       ├── external/             # 多渠道通知客户端（notification_clients/*）
│       └── persistence/          # SQLite 连接、Bootstrap 建表迁移及各表仓储
├── web-ui/src/                   # Vue 3 + TypeScript 前端源码
│   ├── api/                      # HTTP 接口封装（8 个模块）
│   ├── views/                    # 页面视图（9 个视图）
│   ├── components/               # 业务组件与 ui/* 基础组件
│   ├── composables/              # 状态组合式函数（useAuth、useTasks、useResults 等）
│   ├── lib/                      # http.ts、过滤器序列化、日期与对比工具
│   ├── router/                   # Vue Router 路由配置与登录守卫
│   ├── types/                    # TypeScript 类型定义
│   └── i18n/                     # 中英文语言包（含 account-monitor.ts）
└── tests/                        # unit/、integration/、live/、fixtures/
```

---

## 三、核心模块与关键文件

### 1. 应用启动、认证与全局调度
- `src/app.py`：`lifespan` 启动时依次执行 `bootstrap_sqlite_storage()` → 清理过期任务日志 → 重置 `tasks.is_running` → `scheduler_service.reload_jobs()` → `scheduler_service.start()` → 启动后台协程 `run_account_notification_worker()`；同时注册全部路由并挂载 `dist/` 前端 SPA。
- `src/api/auth.py`：Web 管理端登录认证（`/auth/status`、`install_authentication`、`require_authentication`）。
- `src/services/scheduler_service.py`：`SchedulerService`（APScheduler `AsyncIOScheduler`），同时管理两类任务：
  - `task_{id}`：按任务 Cron 触发闲鱼爬虫子进程（`ProcessService.start_task`）。
  - `panzhi_collection`：每 30 秒触发一次 `panzhi_collection.collect_scheduled(scheduled=True)`（内部再按 `enabled` 与 `interval_minutes` 判断是否执行）。
- `src/infrastructure/config/settings.py`：统一管理 `AppSettings`、`NotificationSettings`、`ScraperSettings` 与 `PanzhiLoginSettings`（读取 `.env` 与 `.env.local` 中的 `PANZHI_USERNAME` / `PANZHI_PASSWORD`）。

### 2. 王者荣耀账号子系统（模型、适配器与采集）

#### 领域模型与皮肤字典
- `src/domain/models/game_account.py`：`GameAccountPayload`、`GameAccount`、`Skin`、`AccountObservation`、`MANAGED_ACCOUNT_PLATFORMS = ("panzhi", "pangxie")`。
- `src/domain/skin_catalog.py`：皮肤品质归一化（`skin_quality`）及早期网页 `英雄_皮肤` 拆分（`skin_names`）。
- `src/domain/models/account_rule.py`：`RULE_FIELDS`、三值逻辑条件/组/排除节点（`RuleCondition` / `RuleGroup` / `RuleExclusion`）、`MonitoringPlanInput`。
- `src/domain/models/account_notification.py`：通知全局/方案配置与事件、尝试记录模型。

#### 平台适配器（离线标准化 vs 盼之网页采集）
- `src/infrastructure/adapters/panzhi.py`：`PanzhiAdapter`（`SOURCE = "panzhi:offline:v1"`），纯离线字段转换，不发任何网络请求。
- `src/infrastructure/adapters/crab.py`：`CrabAdapter`（`SOURCE = "pangxie:offline:v1"`），螃蟹详情样本离线转换与字段冲突检测（`field_conflicts`）。
- `src/infrastructure/adapters/xianyu.py`：`XianyuAdapter`（`SOURCE = "xianyu:offline:v1"`），闲鱼本地结果离线转换。
- `src/infrastructure/adapters/panzhi_web.py`：`ListingLinks`、`DetailPage`、`parse_detail()`（`LIVE_SOURCE = "panzhi:web:v1"`），解析盼之 HTML 并调用 `PanzhiAdapter().normalize()`。
- `src/infrastructure/adapters/panzhi_listing_time.py`：`extract_listing_time()`，从详情文本片段解析显式上架/发布时间。
- `src/infrastructure/adapters/panzhi_inventory.py`：Playwright 浏览器自动化控制（`listing_browser`、`recent_source`、`account_source`、`_follow_pages`、`_detail_reader`、`_wait_for_login`、`_verify_access`）。

#### 业务服务层
- `src/services/panzhi_collection.py`：盼之采集编排（`start_recent`、`start_full`、`collect_scheduled`、`pause_full`、`configure`、`status`、`_watchlist` 复查）。
- `src/services/game_account_import_service.py`：`import_game_accounts()`，支持 `csv` / `json` / `jsonl` 及 `panzhi` / `crab` / `xianyu` 适配器批量导入。
- `src/services/game_account_search_service.py`：`search_game_accounts()`，结合规则条件过滤 `panzhi` / `pangxie`。
- `src/services/account_rule_engine.py`：`evaluate_account_rule()` / `evaluate_plan_account()`，三值逻辑（`true`/`false`/`unknown`）+ `unknown_policy` 评估。
- `src/services/monitoring_plan_service.py`：`current_candidates()`、`evaluate_monitoring_plan()`。
- `src/services/account_notification_policy.py`：`evaluate_saved_accounts()`，在账号入库事务内评估方案并按去重键入队 `first_match` / `price_drop` / `important_change`。
- `src/services/account_notification_delivery.py`：`run_account_notification_worker()`，每 3 秒从队列领单并通过 `src/infrastructure/external/notification_clients/bark_client.py` 发送 Bark。

### 3. SQLite 持久化层（`src/infrastructure/persistence/`）
- `sqlite_connection.py` & `sqlite_bootstrap.py`：WAL 模式连接、建表初始化与幂等迁移。
- **核心表分布**：
  - 基础与闲鱼表：`app_metadata`（含 `collector:panzhi:v1` 状态 JSON）、`tasks`、`result_items`、`price_snapshots`、`result_blacklist_rules`、`management_sessions`、`bark_push_tests`。
  - 王者账号表（`game_account_schema.py` / `game_account_repository.py`）：
    - `game_accounts`（主实体，按 `(platform, platform_item_id)` 唯一）
    - `game_account_inputs`（原始输入批次 `raw_content`）
    - `game_account_observations`（每次变更追加观测快照）
    - `panzhi_inventory_queue`（全量采集队列，由 `panzhi_collection._begin_full` 动态创建）
  - 监控方案表（`monitoring_plan_schema.py` / `monitoring_plan_repository.py`）：`monitoring_plans`、`monitoring_plan_versions`、`monitoring_plan_matches`。
  - 账号通知表（`account_notification_schema.py` / `account_notification_repository.py`）：`account_notification_global_settings`、`account_plan_notification_settings`、`account_notification_events`、`account_notification_attempts`。

### 4. API 路由与前端映射

| 后端路由文件 | URL 前缀 | 对应前端 API 封装 | 对应前端视图 / 组件 |
| --- | --- | --- | --- |
| `src/api/routes/game_accounts.py` | `/api/game-accounts` | `web-ui/src/api/accountMonitor.ts` | `GameAccountsView.vue`、`AccountHistoryDialog.vue`、`AccountComparisonDialog.vue` |
| `src/api/routes/panzhi_collection.py` | `/api/collectors/panzhi` | 直调 `http` | `web-ui/src/components/PanzhiCollection.vue` |
| `src/api/routes/monitoring_plans.py` | `/api/monitoring-plans` | `web-ui/src/api/accountMonitor.ts` | `MonitoringPlansView.vue`、`PlanQuickFilters.vue`、`PlanSkinPicker.vue`、`AccountRuleEditor.vue`、`CurrentPlanCandidates.vue` |
| `src/api/routes/account_notifications.py` | `/api/account-notifications` | `web-ui/src/api/accountNotifications.ts` | `AccountNotificationPanel.vue` |
| `src/api/routes/tasks.py` | `/api/tasks` | `web-ui/src/api/tasks.ts` | `TasksView.vue` |
| `src/api/routes/results.py` | `/api/results` | `web-ui/src/api/results.ts` | `ResultsView.vue` |
| `src/api/routes/accounts.py` / `login_state.py` | `/api/accounts` / `/api/login-state` | `web-ui/src/api/accounts.ts` | `AccountsView.vue`（闲鱼账号管理） |
| `src/api/routes/dashboard.py` | `/api/dashboard` | `web-ui/src/api/dashboard.ts` | `DashboardView.vue` |
| `src/api/routes/logs.py` / `settings.py` | `/api/logs` / `/api/settings` | `logs.ts` / `settings.ts` | `LogsView.vue` / `SettingsView.vue` |
| `src/api/routes/websocket.py` | `/ws` | `web-ui/src/services/websocket.ts` | 任务状态/结果实时广播 |

---

## 四、核心数据流与调用关系

### 链路 1：王者荣耀账号采集 / 导入 → 评估 → Bark 推送

```text
[来源 1] 手工录入 / 批量导入 (POST /api/game-accounts 或 /import)
         -> PanzhiAdapter / CrabAdapter / XianyuAdapter 标准化
         -> repository.save_account() / save_imported_accounts()
[来源 2] 盼之采集 (POST /api/collectors/panzhi/run 或 SchedulerService -> collect_scheduled)
         -> panzhi_inventory (Playwright 列表翻页与详情 HTML 读取)
         -> panzhi_web.parse_detail() -> PanzhiAdapter().normalize()
         -> repository.save_collected_account() (合并字段，仅变更时写新 observation)
            │
            ▼ (同一 SQLite 事务内回调 on_saved)
evaluate_saved_accounts() [account_notification_policy.py]
  ├─> evaluate_plan_account() [account_rule_engine.py] -> 写入 monitoring_plan_matches
  └─> 满足首次匹配 / 降价阈值 / 重要字段变更
        -> enqueue_event() 写入 account_notification_events (status='pending')
            │
            ▼ (后台异步轮询)
run_account_notification_worker() [account_notification_delivery.py]
  -> claim_next_event() -> BarkClient 发送 -> finish_event() 记录 attempt
```

### 链路 2：前端账号列表筛选与方案候选查询

```text
GameAccountsView.vue (filters -> gameAccountSearchCriteria)
  -> POST /api/game-accounts/search -> search_game_accounts()
  -> list_accounts(..., platforms=('panzhi','pangxie'), matches=evaluate_account_rule)
  -> 返回最新 observation 聚合后的 GameAccount 分页列表

MonitoringPlansView.vue -> CurrentPlanCandidates.vue
  -> GET /api/monitoring-plans/{id}/candidates -> current_candidates()
  -> 优先复用当前版本 monitoring_plan_matches 缓存，缺失时实时调用 evaluate_plan_account()
```

### 链路 3：闲鱼关键词任务调度

```text
TasksView.vue / SchedulerService (_run_task)
  -> ProcessService.start_task() [process_service.py]
  -> subprocess: python -u spider_v2.py --task-id {id}
  -> scrape_xianyu() [scraper.py] + parsers.py + keyword_rule_engine.py
  -> save_to_jsonl() (写入 SQLite result_items) & record_market_snapshots() (price_snapshots)
  -> notify_product() [notification_service.py]
```

---

## 五、新任务定位速查表

| 后续任务目标 | 优先查看的文件 |
| --- | --- |
| 修改盼之列表翻页、登录态、反爬/验证码提示处理 | `src/infrastructure/adapters/panzhi_inventory.py`、`src/infrastructure/config/settings.py` |
| 修改盼之网页 HTML 字段解析（如补全典藏数量、商品状态） | `src/infrastructure/adapters/panzhi_web.py`、`src/infrastructure/adapters/panzhi_listing_time.py`、`src/infrastructure/adapters/panzhi.py` |
| 调整盼之增量锚点、全量队列、价格复查或调度锁死状态 | `src/services/panzhi_collection.py`、`src/api/routes/panzhi_collection.py`、`src/services/scheduler_service.py` |
| 新增离线导入格式或调整账号字段校验 | `src/domain/models/game_account.py`、`src/services/game_account_import_service.py`、`src/infrastructure/adapters/*.py` |
| 增删筛选规则字段、修改三值逻辑或快捷筛选 UI | `src/domain/models/account_rule.py`、`src/services/account_rule_engine.py`、`web-ui/src/lib/planFilters.ts`、`web-ui/src/components/PlanQuickFilters.vue` |
| 修改账号入库合并策略、观测历史或列表检索 | `src/infrastructure/persistence/game_account_repository.py`、`src/services/game_account_search_service.py`、`src/api/routes/game_accounts.py` |
| 调整账号 Bark 通知触发条件、正文模板或发送重试 | `src/services/account_notification_policy.py`、`src/services/account_notification_delivery.py`、`src/infrastructure/persistence/account_notification_repository.py` |
| 修改闲鱼任务采集、区域筛选或结果展示 | `spider_v2.py`、`src/scraper.py`、`src/parsers.py`、`src/services/process_service.py` |
