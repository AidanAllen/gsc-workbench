# GSC 工作台 · 项目文件与内容结构

> 适用版本：`v1.3.0`（含 Docker Compose 部署） · 整理日期：2026-12-24
>
> 本文面向开发与维护：说明仓库里每个目录 / 文件的职责、分层依赖、启动方式、数据流向、持久化清单与常见改动的落点。
> 使用说明看 [README.md](../README.md)；换环境恢复看 [PROJECT_HANDOVER.md](PROJECT_HANDOVER.md)。

---

## 1. 顶层结构总览

```
gsc-workbench/
├── 部署与配置
│   ├── Dockerfile                 容器镜像（python:3.12-slim + tzdata + 健康检查 + 非 root 运行）
│   ├── docker-compose.yaml        一键部署（env_file: .env，./data:/app/data 与 ./images:/app/images）
│   ├── docker-entrypoint.py       容器入口：root 启动时修正挂载卷属主后降权为 appuser 运行
│   ├── .dockerignore              构建排除（.env / 数据 / 密钥 / 测试文档）
│   ├── requirements.txt           运行时依赖（requests / openpyxl / pycryptodome / PySocks）
│   ├── .env.example               配置模板（入库）；.env 为本地真实配置（不入库）
│   └── .gitignore / .gitattributes
├── 入口与桌面端
│   ├── GSC工作台.exe              scripts/launcher.py 的 PyInstaller 打包产物（不入库，须放根目录）
│   ├── scripts/launcher.py        Windows 可视化控制面板（tkinter + 托盘，仅标准库）
│   ├── scripts/start.bat          Windows 命令行启动入口（在项目根执行）
│   └── web/app.py                 唯一 HTTP 服务入口（默认 127.0.0.1:8788）
├── 核心库  gsc_core/              配置、抓取、加密、导出、调度、对账、单写锁（见 §3）
├── 业务层  web/                   路由分发 + 8 个前端页面 + 业务 service（见 §4）
├── 抓取层  crawler/               命令行抓取脚本（见 §5）
├── 工具    scripts/               launcher.py / start.bat / start.sh / build_exe.py / reset_admin_password.py（见 §6）
├── 测试    tests/                 16 个逻辑测试 + 2 个 golden 基准脚本 + golden_utils 工具（见 §7）
├── 文档    docs/                  本目录文档地图（见 §8）
├── 资源    assets/gsc.ico          面板 / exe / 托盘图标
└── 运行期产物（均不入库）
    ├── data/                      运行数据目录（本机与 Docker 挂载卷同构）
    │   ├── gsc_orders.db          SQLite 主库
    │   ├── logs/                  运行日志、账号会话、RSA 密钥、数据库备份
    │   ├── session_cookie.json    GSC 登录会话（密文）
    │   ├── .gsc_cookie_key        GSC Cookie 加密密钥
    │   └── gsc_meta.json          表单字段元数据快照（开发核查用）
    ├── images/<订单号>/           质检 / 过磅照片（与 data/ 分开存放，独立挂载）
    └── build/ dist/ __pycache__/  构建与缓存产物
```

**入库与忽略边界**：仓库只跟踪源码、模板、测试与文档。`.env`、`data/`（数据库、`logs/`、会话凭据与密钥）、`images/`（照片）、`*.exe`、`build/`、`dist/`、`tests/fixtures/golden_snapshot.json`、`*.xlsx` 均在 `.gitignore` 内。

> **旧数据自动迁移**：旧版本散落在项目根的 `gsc_orders.db`、`logs/`、`.gsc_cookie_key`、`gsc_core/session_cookie.json`，由 `gsc_core/storage.py` 在首次导入 `config`（启动 Web / 抓取 / 测试）时自动迁入 `data/`；曾放在 `data/images/` 的照片则搬回项目根 `images/`（与 `data/` 分离）。新位置已存在的不覆盖，搬不动（被占用）则回退使用旧路径，服务仍可启动。迁移成功后旧路径清空。

---

## 2. 分层架构与依赖方向

```
┌─ 启动 / 部署入口 ────────────────────────────────────────────────────────┐
│ scripts/start.bat · start.sh · launcher.py · Dockerfile · docker-compose │
└───────────────────────────────┬──────────────────────────────────────────┘
                                ▼
┌─ HTTP 路由层（web/app.py）───────────────────────────────────────────────┐
│ 解析请求、登录门禁、角色鉴权、调用 service、格式化响应；不写业务逻辑      │
└───────────────┬──────────────────────────────────┬───────────────────────┘
                ▼                                  ▼
┌─ 业务服务层 web/*_service.py ───────────┐  ┌─ 认证 web/auth_service.py ──┐
│ orders / scheduler / session / reconcile │  │ 账号 / 会话 / IP 绑定 / 限流 │
│ 纯逻辑，不依赖 HTTP 请求对象，可单独单测  │  │ 纯标准库 + pycryptodome      │
└───────────────┬─────────────────────────┘  └─────────────────────────────┘
                ▼
┌─ 核心库层 gsc_core/ ──────────────────────────────────────────────────────┐
│ config · common · identity · http_sso · crypto_protocol · dpapi           │
│ track · deduct · export_excel · reconcile · scheduler · sync_lock         │
│ migrate_sync · http_utils                                                │
└───────────────┬──────────────────────────────────────────────────────────┘
                ▼
   外部与存储：GSC HTTP 接口（只读） · data/gsc_orders.db · data/logs/ · images/ · .env
```

依赖规则：

1. **单向依赖**：`web/app.py → web/*_service.py → gsc_core/*`，`gsc_core` 不反向 import `web`；`crawler/` 与 `web/scheduler_service.py` 共用 `gsc_core` 的抓取逻辑。
2. **路由与服务分离**：`web/app.py` 只做路径分发、鉴权拦截与响应封装；`*_service.py` 不接收 `Handler` / 请求对象，便于直接 `import` 测试。
3. **身份动态注入**：登录后由 `gsc_core/identity.py` 维护 `creatorId / userToken`，抓取（`track.py` / `common.py`）与加密（`crypto_protocol.py`）两侧统一读取，并持久化到 `gsc_session` 表。
4. **扣点唯一口径**：结算 / 页面 / 导出的扣点字段统一从 `gsc_core/deduct.py` 取，不允许各模块自行写映射。
5. **启动器隔离**：`scripts/launcher.py` 是 Windows 桌面外壳，只通过子进程拉起 `web/app.py`，不 import 业务代码；源码方式以脚本上一级为项目根，打包后以 exe 所在目录（项目根）为项目根；容器与服务器部署不使用它。

模块依赖简表（仅列本地模块，按文件顶部 import 统计，含函数内延迟导入）：

| 模块 | 依赖的本地模块 |
| --- | --- |
| `gsc_core/config.py` | `storage`（导入时执行旧数据目录迁移） |
| `gsc_core/storage.py` | 无（仅标准库 `os` / `shutil`） |
| `gsc_core/common.py` | `config`、`identity`、`crypto_protocol`、`migrate_sync`（延迟，避免循环引用） |
| `gsc_core/identity.py` | `config`、`common`（延迟，读 `gsc_session` 并避免循环引用） |
| `gsc_core/track.py` | `identity`、`common`、`crypto_protocol`、`deduct` |
| `gsc_core/sync_lock.py` | `common`、`migrate_sync` |
| `gsc_core/migrate_sync.py` | `common` |
| `gsc_core/export_excel.py` | `config`、`common`、`deduct` |
| `gsc_core/http_sso.py` | `config`、`dpapi`、`identity` |
| `gsc_core/dpapi.py` | `config` |
| `gsc_core/reconcile.py` | `config` |
| `web/app.py` | `gsc_core.*`、`web.*`（auth / orders / reconcile / scheduler / session） |
| `web/orders_service.py` | `gsc_core.reconcile`、`gsc_core.common`、`gsc_core.deduct`、`gsc_core.track` |
| `web/scheduler_service.py` | `gsc_core.sync_lock`、`gsc_core.track`、`gsc_core.common`、`gsc_core.http_sso`、`gsc_core.scheduler` |
| `web/session_service.py` | `gsc_core.config`、`gsc_core.common`、`gsc_core.http_sso` |
| `web/reconcile_service.py` | `gsc_core.reconcile` |
| `web/auth_service.py` | `gsc_core.config`（取 `LOGS_DIR`）+ 标准库 + `Crypto` |
| `crawler/fetch_orders.py` | `gsc_core.common`、`gsc_core.http_sso` |
| `crawler/fetch_track.py` | `gsc_core.common`、`gsc_core.http_sso`、`gsc_core.track` |
| `scripts/reset_admin_password.py` | `web.auth_service` |

---

## 3. 核心库 `gsc_core/`

| 文件 | 职责 | 关键点 / 使用方 |
| --- | --- | --- |
| `__init__.py` | 包声明 | — |
| `config.py` | 集中配置：`BASE_DIR`、`.env` 读取（进程环境变量优先）、`BASE_URL`、超时、`DATA_DIR`、`DB_PATH`、`IMAGE_DIR`、`LOGS_DIR`、`SESSION_COOKIE_PATH`、`COOKIE_KEY_PATH` | 路径优先级：环境变量 > 新默认位置 > 旧位置回退；导入时触发旧数据归位 |
| `storage.py` | 数据目录布局与旧路径自动迁移：数据库（含 `-journal/-wal/-shm`，失败整体回滚）、密钥、Cookie、`logs/` 归入 `data/`；`data/images/` 照片搬回项目根 `images/` | 幂等、不覆盖已有文件；`tests/test_data_dir.py` |
| `common.py` | 平台常量、凭据加载、SQLite 访问与建表、预约单列表翻页与查询、供应商 / 供货类型 / 任务状态与日志 / 同步留痕、`gsc_session`（含 `creator_id`）读写 | 全项目数据访问底座，几乎所有模块都依赖 |
| `crypto_protocol.py` | GSC 加密协议（AES-128-CBC + RSA） | 磅单等加密接口的请求 / 响应加解密 |
| `http_sso.py` | 浪潮 InspurId CAS 单点登录、`requests.Session` 构造与代理解析（`GSC_USE_PROXY`，默认直连 `trust_env=False`）、Cookie 加密落盘与回灌 | 抓取与 Web 会话探测共用 |
| `identity.py` | 当前用户身份（`creatorId` / `userToken`）：内存缓存 + 库内回填 | `set_creator_id` 同时写 `gsc_session` |
| `dpapi.py` | 跨平台会话凭据加密封装（AES-256-GCM + PBKDF2），加密 `data/session_cookie.json` | 密钥默认 `data/.gsc_cookie_key`（`GSC_COOKIE_KEY_PATH` 可覆盖），来源 `config.COOKIE_KEY_PATH` |
| `track.py` | 磅单字段 + 质检 / 过磅照片抓取核心（统一同步、命令行抓取共用） | 照片落 `images/<订单号>/[license/]`（项目根 `images/`，与 `data/` 分开）；写库走幂等 upsert 与写边界 |
| `deduct.py` | 质检扣点映射：结算口径 `statement_deduct_values()`、页面口径 `quality_deduct_values()` / `bamboo_deduct_values()` | 抓取 / 网站 / 导出共用唯一口径 |
| `export_excel.py` | Excel 导出：下游对账单（品类表 + 每日送货单 + A2 动态数组公式）与上游结算单 | 文件名规则、`.env` 业务名称、`openpyxl` |
| `reconcile.py` | 完成对账持久化：导出日志 `reconcile_export_log`、已对账日期 `reconcile_mark_day`，标记 / 取消 / 区间合并 / 查询 | 自动建表，旧表自动迁移 |
| `scheduler.py` | 轻量 cron 解析（`*`、数字、范围、步进、列表）与到点判断 | 零第三方依赖 |
| `sync_lock.py` | 跨进程单写租约（`sync_lease`：`BEGIN IMMEDIATE` + TTL + owner 校验 + 心跳续租） | 防定时任务与手动触发双写 |
| `migrate_sync.py` | 同步相关表结构迁移（`track_pound`、同步留痕表等），可重复执行、自动补列 | 首次访问数据库时自动运行 |
| `http_utils.py` | Web 公共基类 `BaseHandler`（JSON / HTML / 静态文件响应、CORS 收紧）与 `serve_photo` | 供 `web/app.py` 继承使用 |

SQLite 主要数据表：`orders`、`track_pound`、`task_state`、`task_logs`、`sync_lease`、`sync_receipt`、`sync_skip_log`、`sync_watermark`、`order_status_event`、`reconcile_export_log`、`reconcile_mark_day`、`suppliers`、`supply_type_config`、`gsc_session`。

---

## 4. 网页与业务服务 `web/`

### 4.1 Python 模块

| 文件 | 职责 |
| --- | --- |
| `__init__.py` | 包声明（业务逻辑层不放路由） |
| `app.py` | 唯一 HTTP 入口：路由分发、登录门禁与角色鉴权、调用 service、响应封装；`main()` 支持 `--host`（默认 `GSC_HOST` 或 `127.0.0.1`）、`--port`（默认 8788）、`--no-restore-tasks`；启动时恢复定时任务 |
| `auth_service.py` | 登录门禁：PBKDF2 密码哈希、RSA-OAEP 密文传输、Cookie 会话、IP 绑定、最多 3 端登录与淘汰、按会话踢出、两级锁定、敏感接口限流；数据落 `data/logs/auth.json`、`sessions.json`、`auth_lockout.json`、`auth_rsa.pem` |
| `orders_service.py` | 预约单分页查询（筛选下推 SQL）、供货跟踪数据组装（含按产品类型 / 状态动态拼装的质检扣点区块） |
| `scheduler_service.py` | `TaskRunner` 后台线程 + cron 调度；「统一同步」（`sync`）任务执行逻辑（列表刷新、磅单增量、未结算兜底、照片、留痕） |
| `session_service.py` | GSC 会话状态：登录探测、缓存、刷新、接口探测（`/api/status`、`/api/probe`、`/api/refresh`） |
| `reconcile_service.py` | 完成对账业务封装：记录导出日志、查询日志 / 标记、设置标记范围 |

### 4.2 前端页面与样式

| 文件 | 页面 / 用途 | 访问角色 |
| --- | --- | --- |
| `index.html` | 工作台外壳：左侧导航 + iframe 内容区 + 头像抽屉 + 页面可见性广播 | 全部登录用户（按角色显隐导航） |
| `login.html` | 登录页（取 RSA 公钥加密密码后提交） | 匿名 |
| `orders_page.html` | 木片预约：列表 / 详情 / 供货跟踪 / 导出弹窗 / 图片灯箱（缩放、左右切换） | 全部登录用户 |
| `reconcile_page.html` | 完成对账：对账日历（展示态 / 编辑态）、导出日志筛选与分页 | 全部登录用户 |
| `scheduler_page.html` | 定时任务：任务卡片、cron 编辑、回执 / 跳过记录 / 日志 | 仅管理员 |
| `test_page.html` | 接口测试：登录状态检测与接口探测 | 仅管理员 |
| `config_page.html` | 供应商配置：供货类型减价、乙方信息（含简称）、合同号、图标字与配色 | 仅管理员 |
| `users_page.html` | 用户管理：增删用户、改密 / 角色 / 昵称、在线会话与踢出 | 仅管理员 |
| `common.css` | 各页面共用的设计变量与组件样式 | 公开静态资源 |

### 4.3 路由与权限（`web/app.py`）

| 类别 | 路径 | 说明 |
| --- | --- | --- |
| 页面 | `/`、`/orders`、`/reconcile` | 全员（`/` 为外壳，其余为 iframe 子页） |
| 页面 | `/scheduler`、`/test`、`/config`、`/users` | 仅管理员；普通用户访问 302 回 `/orders` |
| 公开 | `/login`、`/login.html`、`/common.css`、`/favicon.ico`、`/api/auth/*` | 登录页资源与认证接口 |
| 静态 | `/photos/<订单号>/[license/]<文件名>` | 登录后可访问（照片） |
| 全员接口 | `/api/orders`、`/api/order/<id>`、`/api/track/<id>`、`/api/export`、`/api/export/suppliers`、`/api/status`、`/api/reconcile/*` | 普通用户白名单；越权管理接口返回 403 |
| 管理接口 | `/api/tasks*`、`/api/scheduler_stats`、`/api/probe`、`/api/refresh`、`/api/suppliers*`、`/api/supply-types`、`/api/users*`、`/api/diag/headers` | 仅管理员 |
| 认证接口 | `/api/auth/pubkey`、`/api/auth/login`、`/api/auth/logout`、`/api/auth/whoami`、`/api/auth/password`、`/api/auth/profile` | 登录 / 登出 / 初始化 / 个人资料 |

鉴权链路：`_require_auth`（登录态 + 会话有效性 + IP 绑定）→ `_check_permission`（角色白名单）→ 路由处理。

---

## 5. 命令行抓取 `crawler/`

| 文件 | 职责 | 常用参数 |
| --- | --- | --- |
| `fetch_orders.py` | 抓预约单列表（进行中 + 已完成）写入 `orders` | 无（直接运行） |
| `fetch_track.py` | 抓磅单字段 + 质检 / 过磅照片（增量）；内部调用 `gsc_core.track` | `--group 进行中`、`--only-images`、`--no-images`、`--no-sync`、`--limit N` |

日常无需手动执行，由 `web/scheduler_service.py` 的「统一同步」任务自动调度；命令行仅用于补数据 / 调试。

---

## 6. 启动、构建与运维脚本

| 文件 | 平台 | 作用 |
| --- | --- | --- |
| `scripts/start.bat` | Windows | 在项目根执行（内部切到上一级目录）；按顺序探测带 `requests + openpyxl` 的解释器（可用 `GSC_PYTHON` 指定），`python -u web/app.py --port %PORT%`，日志追加到 `data/logs/web.log` |
| `scripts/start.sh` | Git Bash / Linux | 同上（默认 8788），端口占用检查，日志 `tee -a data/logs/web.log` |
| `scripts/launcher.py` | Windows | 图形控制面板：启停 / 重启服务、打开 Web、开机自启（`HKCU\...\Run`，启动时自动把指向旧位置的自启项改写为当前启动方式）、托盘常驻；设置存 `data/logs/launcher_settings.json`；零第三方依赖；源码方式在项目根执行 `pythonw scripts\launcher.py` |
| `scripts/build_exe.py` | Windows | 用 PyInstaller 把 `scripts/launcher.py` 打包为单文件 `GSC工作台.exe` 并复制到项目根目录（需 `pip install pyinstaller`） |
| `scripts/reset_admin_password.py` | 跨平台 / 容器 | 管理员忘记密码时直接改写 `data/logs/auth.json`（通过 `web.auth_service` 同一哈希算法），并撤销该账号会话 |
| `Dockerfile` | 容器 | 默认走国内源：`docker.m.daocloud.io/library/python:3.12-slim`（`PYTHON_IMAGE` 可覆盖）+ `tzdata`、apt/pip 用 `mirrors.aliyun.com`（`APT_MIRROR` / `PIP_INDEX_URL` 可覆盖），`TZ=Asia/Shanghai`，应用以非 root（`appuser`，1000:1001，对应 fnOS 的 `admin` 用户）运行（代码目录构建期 chown + `a+rX`，避免 NAS 检出的 600/700 权限导致 `Errno 13`），暴露 8788，健康检查探测 `/login`，入口 `docker-entrypoint.py` 再 exec `web/app.py --host 0.0.0.0 --port 8788` |
| `docker-entrypoint.py` | 容器 | 以 root 启动时把 `/app/data`、`/app/images` 下非 `appuser` 属主的条目改为 1000:1001（已正确则跳过，重复启动无副作用）后降权为 `appuser` 并 exec CMD；非 root 启动直接 exec。兼容 fnOS / 群晖等 root 执行 compose 导致挂载卷属主为 root 的场景 |
| `docker-compose.yaml` | 容器 | `env_file: .env` 注入凭据；端口默认 `127.0.0.1:8788`（可用 `GSC_BIND_ADDR` / `GSC_PORT` 覆盖），并同时映射 IPv6（`GSC_BIND_ADDR6`，默认 `::1` 仅本机，公网 IPv6 设 `::`），兼容 IPv4 / IPv6 双栈直连；`./data:/app/data`（数据库 / 日志 / 账号 / 凭据）与 `./images:/app/images`（照片）分开挂载；`host.docker.internal` 映射；json-file 日志轮转 |
| `.dockerignore` | 容器 | 构建时排除 `.env`、数据、密钥、测试、文档、打包产物 |

> 打包后的 `GSC工作台.exe` 只是面板外壳，运行时仍依赖项目目录里的 `web/app.py` 和带依赖的 Python 解释器，不能单独拷走使用。

---

## 7. 测试 `tests/`

测试是**独立可运行脚本**（不用 pytest / unittest），统一 `python tests/test_xxx.py` 运行；含依赖的用例（`openpyxl`、`pycryptodome`）需用装好依赖的解释器（如 `C:\Python\Python314\python.exe`）。逻辑测试均在临时目录 / 临时 SQLite 库上运行，不读写真实数据。

### 7.1 逻辑测试（16 个）

| 领域 | 测试文件 | 覆盖内容 |
| --- | --- | --- |
| 抓取与同步 | `test_sync_lock.py` | 单写租约互斥 / 过期抢占 / owner 校验 / 拦截记录 |
| | `test_skip_classify.py` | 跳过原因分类 / 同轮去重 / 覆盖 |
| | `test_write_scope.py` | `new` / `transition` / `unsettled` / `backfill` 各来源写边界 |
| | `test_idempotent.py` | 幂等写入与状态跃迁（走真实 `resync_pound` 入口，仅替换网络桩） |
| | `test_unified_sync.py` | 统一同步来源分流 / 早停 |
| | `test_voided_hidden.py` | 作废单标记与隐藏 |
| | `test_unsettled_voided.py` | 作废单排除出未结算重抓队列 |
| | `test_identity.py` | 用户 ID 自动注入、写库与重启回填 |
| | `test_proxy.py` | `GSC_USE_PROXY` 解析（直连 / 旧开关 / http / socks5 / 省略协议 / 带账号密码） |
| 口径与导出 | `test_deduct_mapping.py` | 9 个结算扣点字段映射契约 |
| | `test_date_filter.py` | 录单日期 / 磅单日期筛选口径 |
| | `test_settlement_layout.py` | 上游结算单版式、公式、文件名、供应商简称 |
| | `test_statement_sheets.py` | 下游对账单：品类表 / 每日送货单 / A2 动态数组公式 / 多品类 |
| 对账与认证 | `test_reconcile.py` | 导出日志 CRUD / 筛选、已对账标记、旧表迁移、service 封装 |
| | `test_auth_sessions.py` | 多端会话上限、按会话踢出、失效原因 |
| 数据目录 | `test_data_dir.py` | 旧路径到 `data/` 自动迁移（含 DB 伴生文件与回滚）、`data/images/` 搬回 `images/`、不覆盖已有文件、幂等、默认路径（`data/` 与 `images/`）、显式环境变量优先 |

### 7.2 Golden 基准比对

| 文件 | 作用 |
| --- | --- |
| `golden_utils.py` | 快照导出 / 逐字段比对工具 |
| `test_golden.py` | 当前库与基准快照比对（`--update` 刷新基准） |
| `test_golden_sensitivity.py` | 基准夹具自身灵敏度（双向验证） |
| `fixtures/golden_snapshot.json` | 基准快照，含真实业务数据，已 gitignore（本地首次 `test_golden.py --update` 生成） |

---

## 8. 文档 `docs/`

| 文档 | 内容 |
| --- | --- |
| [`../README.md`](../README.md) | 使用总览：快速开始、日常使用、登录门禁、导出、配置、核心机制、版本历史 |
| [`PROJECT_STRUCTURE.md`](PROJECT_STRUCTURE.md) | 本文：文件职责、分层依赖、路由权限、数据持久化、改动落点 |
| [`PROJECT_HANDOVER.md`](PROJECT_HANDOVER.md) | 交接与换机恢复：全部会话改动总览、关键决策 |
| [`EXPERIENCE.md`](EXPERIENCE.md) | 开发经验与踩坑记录（字段口径、环境坑、测试约定） |
| [`SESSION_ARCHIVE.md`](SESSION_ARCHIVE.md) | 2026-12-06 ~ 12-19 会话归档与提交时间线 |
| [`DOWNSTREAM_STATEMENT_CHANGES.md`](DOWNSTREAM_STATEMENT_CHANGES.md) | 下游对账单版式 / 公式 / 验证 / 已知差异 |
| [`DEPLOY_CHECKLIST.md`](DEPLOY_CHECKLIST.md) | HTTPS 反代（1Panel / Nginx）与头透传验证清单 |
| [`_source_evidence.md`](_source_evidence.md) | 字段与接口取值的源码级核查记录 |

---

## 9. 数据持久化与运行时文件

运行数据分两处（本机与容器布局同构）：`data/` 放数据库 / 日志 / 账号 / 凭据（容器内 `/app/data`），项目根 `images/` 放照片（容器内 `/app/images`）。路径优先级：**显式环境变量 > 新默认位置 > 旧位置兼容回退**（仅当新位置尚无该文件且旧位置存在时使用，用于迁移失败场景）。

| 内容 | 默认路径（项目根） | 覆盖用环境变量 | 容器卷内路径 | 入库 |
| --- | --- | --- | --- | --- |
| SQLite 主库 | `data/gsc_orders.db` | `GSC_DB_PATH` | `/app/data/gsc_orders.db`（`./data` 挂载） | 否 |
| 质检 / 过磅照片 | `images/` | `GSC_IMAGE_DIR` | `/app/images`（`./images` 挂载，独立卷） | 否 |
| 工作台账号 / 会话 / 锁定 / RSA 密钥 | `data/logs/auth.json`、`sessions.json`、`auth_lockout.json`、`auth_rsa.pem` | `GSC_LOGS_DIR` | `/app/data/logs` | 否 |
| GSC 登录 Cookie（密文） | `data/session_cookie.json` | `GSC_SESSION_COOKIE_PATH` | `/app/data/session_cookie.json` | 否 |
| Cookie 加密密钥 | `data/.gsc_cookie_key` | `GSC_COOKIE_KEY_PATH` | `/app/data/.gsc_cookie_key` | 否 |
| 运行日志 / 备份 / 面板设置 | `data/logs/`（`web.log`、`web-<端口>.log`、`launcher_*.log`、`launcher_settings.json`、`db-backups/`） | Docker 下进程日志走 stdout（`docker compose logs`） | — | 否 |
| 业务配置 | `.env` | 进程环境变量优先于 `.env` | compose `env_file: .env` 运行时注入 | 否 |
| 表单元数据快照 | `data/gsc_meta.json` | — | — | 否 |
| Docker 持久化目录 | `data/` 与 `images/`（首次导入 `config` 时自动创建 `data/`，`images/` 在首次下载照片时创建） | Docker 首次启动自动创建并挂载 | 宿主机 `./data` → `/app/data`、`./images` → `/app/images` | 否 |

**旧路径迁移**：旧版本的 `gsc_orders.db`、`logs/`、`.gsc_cookie_key`、`gsc_core/session_cookie.json` 会在首次启动时被 `gsc_core/storage.py` 自动搬入 `data/`；曾放在 `data/images/` 的照片搬回项目根 `images/`（幂等、不覆盖已存在的目标文件；数据库伴生文件一起迁移，任一侧车搬不动则回滚主库；搬迁失败不会阻断启动，自动回退使用旧路径）。

备份约定：本机改库前备份到 `data/logs/db-backups/`（保留最近 5 份）；Docker 部署或换机备份 `data/`、`images/` 与 `.env` 即可（`data/` 含数据库、日志、账号、会话与 Cookie，`images/` 为照片，可分别备份 / 放到独立磁盘）。

---

## 10. 环境变量速查

| 变量 | 作用 | 默认 / 备注 |
| --- | --- | --- |
| `INSPUR_USERNAME` / `INSPUR_PASSWORD` | 浪潮 InspurId 单点登录账号 | 必填，仅放 `.env` |
| `GSC_BASE_URL` | GSC 平台基础地址 | 必填，`.env` |
| `GSC_USE_PROXY` | 代理地址（`http://` / `socks5://`，可省略协议） | 留空强制直连；容器内访问宿主机代理用 `http://host.docker.internal:7890` |
| `GSC_SETTLE_BUYER_SHORT` / `GSC_SETTLE_MILL_SHORT` | 结算单文件名中的需方 / 纸厂简称 | 可选 |
| `GSC_DELIVERY_BUYER` / `GSC_DELIVERY_ADDR` | 每日送货单收货单位 / 地址 | 可选 |
| `GSC_IMAGE_DIR` | 照片目录（应用进程读取） | 默认项目根 `images/`（与 `data/` 分开）；相对路径按项目根解析；Docker 部署留空（容器内默认 `/app/images`） |
| `GSC_HOST_DATA_DIR` / `GSC_HOST_IMAGES_DIR` | Docker Compose 宿主机挂载路径（仅 compose 插值，应用不读） | 默认 `./data` / `./images`；容器内路径固定 `/app/data`、`/app/images` |
| `GSC_DB_PATH` | SQLite 路径 | 默认 `data/gsc_orders.db` |
| `GSC_LOGS_DIR` | 日志 / 工作台认证数据目录 | 默认 `data/logs/` |
| `GSC_SESSION_COOKIE_PATH` | GSC Cookie 文件 | 默认 `data/session_cookie.json` |
| `GSC_COOKIE_KEY_PATH` | Cookie 加密密钥文件 | 默认 `data/.gsc_cookie_key` |
| `GSC_HOST` | `web/app.py --host` 的默认值 | 默认 `127.0.0.1`；容器为 `0.0.0.0` |
| `GSC_PYTHON` | `scripts/start.bat` / `scripts/launcher.py` 指定解释器 | 可选 |
| `GSC_PORT` / `GSC_BIND_ADDR` / `GSC_BIND_ADDR6` | 仅 compose 端口映射 | 默认 `8788` / `127.0.0.1` / `::1`（IPv6 绑定地址） |

---

## 11. 常见改动落点

| 要改什么 | 主要文件 | 联动 / 验证 |
| --- | --- | --- |
| 新增页面 | `web/<name>_page.html` | `web/app.py`（`PAGES`、`_USER_PAGES` 或管理员校验）→ `web/index.html`（导航项 / iframe / `ROUTES`）→ 相关测试 |
| 新增接口 | `web/app.py` 路由 | 逻辑放 `web/*_service.py`；普通用户接口需加入 `_USER_API_PREFIXES`，管理接口走管理员校验 |
| 新增 / 调整抓取字段 | `gsc_core/track.py`、`gsc_core/deduct.py` | 写边界（`test_write_scope`、`test_idempotent`）、扣点映射（`test_deduct_mapping`）、golden 基准 |
| 调整导出模板 | `gsc_core/export_excel.py` | `test_settlement_layout.py`、`test_statement_sheets.py`，核对 `docs/DOWNSTREAM_STATEMENT_CHANGES.md` |
| 调整表结构 | `gsc_core/common.py` / `migrate_sync.py` / `reconcile.py` | 必须幂等、兼容旧库自动补列；先备份 `data/gsc_orders.db` |
| 新增定时任务 / 改 cron | `web/scheduler_service.py`、`gsc_core/scheduler.py` | `tests/test_unified_sync.py`；前端 `scheduler_page.html` |
| 登录 / 权限策略 | `web/auth_service.py`、`web/app.py` | `tests/test_auth_sessions.py`，同步 README「登录门禁」 |
| 新增运行时存储文件 | 默认放 `data/`（或提供环境变量覆盖） | 同步 `gsc_core/storage.py` 迁移清单（旧位置存在时）与本文 §9 |
| 启动方式 / 部署 | `scripts/start.bat`、`scripts/start.sh`、`scripts/launcher.py`、`Dockerfile`、`docker-compose.yaml` | 同步 `.env.example` 与 README 快速开始 |
| 新增环境变量 | `gsc_core/config.py`（或对应模块） | `.env.example` 占位 → `docker-compose.yaml` environment（容器需要时）→ README / 本文 §10 |

---

## 12. 维护约定

1. **文件增删或移动**时，同步更新本文 §1 / §3–§8 与 `README.md` 的目录结构。
2. **新增环境变量**只写 `.env.example` 占位，不提交真实值；容器专属路径在 `docker-compose.yaml` 的 `environment` 中显式声明。
3. **新增运行时数据文件**一律放 `data/` 下（已整体 gitignore），照片类大文件放项目根 `images/`（同样 gitignore，Docker 下独立挂载）；确需放别处时提供环境变量覆盖并在本文 §9 登记，同时评估是否加入 `gsc_core/storage.py` 的旧路径迁移清单并补 `tests/test_data_dir.py`。
4. **测试与文档同步**：新增逻辑测试后同步 `README.md` 测试清单与 `docs/PROJECT_HANDOVER.md`。
