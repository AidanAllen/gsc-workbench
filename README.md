# 建晖 GSC 工作台

从建晖纸业 GSC 平台抓取「木片预约单 / 磅单 / 质检与过磅照片」，落库到本地 SQLite，并提供一个纯本地的网页工作台做展示、定时同步和 Excel 对账结算单导出。**全程纯 HTTP 接口实现，零浏览器 / 零 CDP**，对 GSC 平台只读，不新增、不修改、不删除任何线上数据。

- **可视化面板**：Windows 上一键启停 / 重启 / 打开网页 / 开机自启 / 托盘常驻，双击 `GSC工作台.exe` 即用。
- **统一同步**：一个定时任务搞定「进行中订单刷新 + 已完成磅单增量抓取」，带跨进程单写锁与幂等保护。
- **对账 / 结算单导出**：按当前筛选条件导出，严格复刻线下 Excel 模板与计重、计价口径。

---

## 目录

- [快速开始](#快速开始)
- [日常使用](#日常使用)
  - [可视化控制面板（推荐）](#可视化控制面板推荐)
  - [网页工作台](#网页工作台)
  - [命令行抓取](#命令行抓取)
  - [定时任务](#定时任务)
  - [导出 Excel](#导出-excel)
- [目录结构](#目录结构)
- [配置](#配置)
- [核心机制](#核心机制)
  - [质检扣点口径](#质检扣点口径)
  - [结算价格口径](#结算价格口径)
  - [统一同步](#统一同步)
  - [逆向接口](#逆向接口)
- [测试](#测试)
- [数据库与备份约定](#数据库与备份约定)
- [注意事项](#注意事项)
- [项目交接与恢复指南](docs/PROJECT_HANDOVER.md)（换电脑 / 新环境必读）

---

## 快速开始

### 1. 安装依赖

```bash
pip install -r requirements.txt
```

三个运行时依赖：`requests`（抓取 / 登录）、`openpyxl`（导出 Excel）、`pycryptodome`（`import Crypto`，磅单字段的 AES/RSA 解密，**缺了核心模块无法 import**）。Python 3.8+ 均可。打包 exe 另需 `pyinstaller`，仅构建时用、正常运行不用。

### 2. 配置凭据

复制 `.env.example` 为 `.env`，只需填浪潮 GSC 账号密码：

```ini
INSPUR_USERNAME=<浪潮账号手机号>
INSPUR_PASSWORD=<浪潮账号密码>
```

> **用户 ID 无需配置**：登录后自动从 GSC `userinfos/data` 接口获取（`userInfo.id`，同时用作请求体 `userId` 和 `userToken`），通过 `gsc_login/identity.py` 动态注入抓取与加密两侧。`.env` 里的 `GSC_CREATOR_ID` 仅作为未登录时的兼容回退，正常留空即可。换账号也不用手改。
>
> `.env` 含明文密码，已在 `.gitignore` 中排除，**切勿提交或外发**。代码实际读取的是 `INSPUR_USERNAME / INSPUR_PASSWORD`；`.env.example` 里另有 `GSC_USERNAME / GSC_PASSWORD` 为预留登录方式，当前版本不使用。

### 3. 启动

Windows 日常使用直接双击项目根目录的 **`GSC工作台.exe`**，然后点面板里的「打开 Web」即可。其他方式见下方[日常使用](#日常使用)。浏览器访问 `http://127.0.0.1:8788/`。

---

## 日常使用

### 可视化控制面板（推荐）

双击 **`GSC工作台.exe`** 打开图形面板（也可 `pythonw launcher.py` 以源码方式启动）。面板自绘 UI、只依赖标准库，不需要额外安装任何东西。

| 功能 | 说明 |
| --- | --- |
| 启动 / 停止 / 重启服务 | 面板以独立子进程方式拉起 `web/app.py --port 8788`；面板退出不影响服务 |
| 打开 Web | 浏览器直达 `http://127.0.0.1:8788/`（服务未运行时会询问是否先启动） |
| 开机自启 | 写入 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\GSCWorkbench`，登录后自动起服务并收进托盘 |
| 托盘常驻 | 关窗即缩到托盘；右键托盘图标可直接启停 / 重启 / 打开 Web；「退出（服务继续运行）」只关面板 |

几个约定：

- **exe 只是外壳**：`GSC工作台.exe`（PyInstaller 单文件、`--windowed` 无控制台、约 12 MB，由 `scripts/build_exe.py` 打包，不入库）内嵌 Python 与 tkinter，负责 UI / 托盘；**Web 服务仍用项目目录下装了 `requests / openpyxl` 的解释器**。因此 exe 必须留在项目根目录使用，不能单独拷走。重新打包：`python scripts/build_exe.py`。
- **解释器自动探测**：服务解释器按 `start.bat` 的顺序挑选，校验 `requests + openpyxl` 可用后使用，也可用环境变量 `GSC_PYTHON` 指定；打包版会跳过 exe 自身。
- **接管已有服务**：若服务是 `start.bat` 起的（端口已占用），面板打开后会直接显示「运行中 + PID」，停止 / 重启照常可用。
- **日志降级**：`start.bat` 用 `>>` 独占 `logs/web.log`，此时面板启动改用 `logs/web-<端口>.log`，日志区自动跟随切换。
- **图标**：`assets/gsc.ico` 由 Q 版立绘抠图后生成，含 16/20/24/32/40/48/64/128/256 九档，窗口 / 托盘 / exe 共用；文件缺失时面板退回内置占位图标，不会报错。面板启动失败会写 `logs/launcher_error.log` 并弹窗。
- **托盘图标找不到**：Win11 默认把新图标收进任务栏 `^` 溢出区，拖出来即可固定。

命令行参数：

```bash
GSC工作台.exe --start          # 打开面板并立即启动服务
GSC工作台.exe --tray           # 静默进托盘（开机自启走这个）
GSC工作台.exe --port 9000      # 覆盖默认端口
```

### 网页工作台

```bash
python web/app.py              # 默认 127.0.0.1:8788
python web/app.py --port 9000  # 换端口
```

浏览器打开 `http://127.0.0.1:8788/`，左侧导航切换三个面板，全部只读：

- **木片预约**：预约单列表 + 详情 + 电子磅单 / 供货跟踪，支持按单号 / 流水号 / 车牌 / 司机 / 供应商搜索。
- **定时任务**：统一同步的管理面板。
- **接口测试**：登录状态检测与接口探测。

也可双击 `start.bat` 启动（日志写入 `logs/web.log`，关窗口即停服务）。

### 命令行抓取

一般不需要手动执行——定时任务会自动跑。仅在补数据 / 调试时使用：

```bash
python crawler/fetch_orders.py          # 抓预约单列表（进行中 + 已完成）

python crawler/fetch_track.py           # 抓磅单字段 + 质检/过磅照片（增量）
python crawler/fetch_track.py --group 进行中   # 只抓「进行中」订单的磅单
python crawler/fetch_track.py --only-images   # 只补照片（字段已入库）
python crawler/fetch_track.py --no-images     # 只抓字段不抓照片
python crawler/fetch_track.py --no-sync       # 不同步线上列表，直接用本地 orders 增量抓
python crawler/fetch_track.py --limit 5       # 只抓前 N 笔（调试）
```

### 定时任务

定时任务在网页工作台的「定时任务」面板（`/scheduler`）里管理，无需单独命令行进程。默认只有一张卡片 **「统一同步」（`sync`）**，默认 cron `0 8-23 * * *`（每天 8:00～23:00 整点各执行一次，共 16 次），可在面板里改。

cron 支持 `*`、数字、范围 `a-b`、步进 `*/n`、列表 `a,b`。

> **重启不丢任务**：每个任务的 cron 表达式和「运行 / 停止」开关写入数据库 `task_state` 表，`web/app.py` 启动时自动恢复。需要「干净启动」时加 `--no-restore-tasks`：
>
> ```bash
> python web/app.py --no-restore-tasks
> ```

### 导出 Excel

木片预约页右上角两个导出按钮，都会导出**当前筛选条件**下的全部数据（当前 tab + 状态 + 品类 + 搜索词 + 入场日期范围，一次导全量，不受分页影响），接口为 `GET /api/export?...&format=...`。

| 按钮 | format | 模板 | 说明 |
| --- | --- | --- | --- |
| 导出 Excel | 缺省 / `duizhang` | 木片对账单 | 复刻 `工作簿1.xlsx`：标题合并、21 列表头、明细、合计、签名区；只对司磅重量 / 结算重量 / 销售含税总价三列求和，未过磅订单占行但重量留空 |
| 导出对账单 | `settlement` | 木片结算单 | 复刻 `木片结算单（2026.11.30）.xlsx`：甲乙双方信息、合同编号、21 列、本期合计、盖章 / 经办人 / 审核；「已支付进度款 / 还应支付」留空手填 |

---

## 目录结构

```
gsc-workbench/
├── .env                      # 浪潮账号密码（用户 ID 自动获取，不提交）
├── .env.example              # 配置模板
├── requirements.txt          # 依赖：requests / openpyxl
├── launcher.py               # Windows 可视化控制面板源码
├── GSC工作台.exe             # 面板 exe（打包产物，不入库）
├── start.bat                 # 命令行启动服务（日志 → logs/web.log）
├── README.md
│
├── gsc_login/                # 核心库
│   ├── config.py             #   项目路径 / 平台地址 / 凭据读取
│   ├── common.py             #   公共常量 + 凭据加载 + 列表翻页 + 数据库查询
│   ├── crypto_protocol.py    #   加密协议（AES-128-CBC + RSA）
│   ├── http_sso.py           #   浪潮 InspurId CAS 单点登录
│   ├── identity.py           #   当前用户 ID（登录后自动获取，抓取/加密共用）
│   ├── track.py              #   磅单字段 + 照片抓取核心（爬取 / 定时共用）
│   ├── deduct.py             #   质检扣点的统一映射（抓取 / 网站 / 导出共用）
│   ├── export_excel.py       #   Excel 导出（对账单 / 结算单）
│   ├── scheduler.py          #   轻量 cron 解析与调度（零依赖）
│   ├── sync_lock.py          #   跨进程单写锁（租约 + 心跳 + owner 校验）
│   ├── migrate_sync.py       #   同步相关表结构迁移
│   └── http_utils.py         #   Web 服务公共基类（JSON / HTML / 静态文件响应）
│
├── crawler/                  # 【数据抓取】
│   ├── fetch_orders.py       #   抓预约单列表（进行中 + 已完成）
│   └── fetch_track.py        #   抓磅单字段 + 质检 / 过磅照片（增量）
│
├── web/                      # 【网页展示 + 定时控制】
│   ├── app.py                #   唯一 HTTP 入口（8788 端口），只负责路由
│   ├── orders_service.py     #   预约单列表 / 供货跟踪数据组装
│   ├── scheduler_service.py  #   定时任务执行逻辑
│   ├── session_service.py    #   登录会话检测与重登
│   ├── index.html            #   统一工作台外壳（左侧导航 + iframe）
│   ├── orders_page.html      #   木片预约页
│   ├── scheduler_page.html   #   定时任务面板
│   ├── test_page.html        #   登录状态测试页
│   └── common.css            #   四个页面共用的设计变量与组件样式
│
├── scripts/                  # 开发 / 运维脚本
│   ├── build_exe.py          #   一键打包 exe（PyInstaller，带图标与版本信息）
│   └── start.sh              #   Git Bash / Linux 下启动服务
├── docs/
│   ├── PROJECT_HANDOVER.md   #   换电脑恢复 + 全部会话改动总览（交接必读）
│   ├── CHANGELOG-2026-12-09-identity.md
│   │                         #   用户 ID 自动获取改动说明
│   └── _source_evidence.md   #   字段与接口取值的源码级核查记录
├── assets/gsc.ico            #   面板 / exe / 托盘图标（九档）
├── tests/                    #   独立测试脚本（见「测试」）
│
├── gsc_orders.db             # SQLite 数据库（不提交）
├── images/                   # 照片，每订单一文件夹（不提交）
│   └── <订单号>/             #   质检照片 + 过磅照片
└── logs/                     # 日志、数据库备份归档（不提交）
```

> **分层约定**：`web/app.py` 只解析请求、调用 service、返回响应，不写业务逻辑；三个 `*_service.py` 是纯逻辑模块，不依赖 HTTP 对象，可直接 import 测试。

---

## 配置

除 `.env` 凭据外，`gsc_login/config.py` 集中了可调参数：平台地址 `http://gsc.jianhuipaper.com:3905`、请求超时 30 秒、数据库与照片目录路径。改配置无需触碰业务逻辑。

- 状态码映射：`PREORDERSTATUS` 1=未取号、2=已取号、3=已入场、4=已完成；进行中 = `[1,2,3,7]`，已完成 = `[4,5,6]`。
- 代理：`.env` 里 `GSC_USE_PROXY=1` 表示请求走系统 / 环境代理，默认直连。从带 `HTTP_PROXY` 的终端启动时若误走本机代理，单张照片可能拖几分钟甚至 502，一轮刷新会像卡死——遇到这种情况显式直连即可。

---

## 核心机制

### 质检扣点口径

字段来源经**登录 GSC 抓取表单设计元数据**核实（接口 `MobileForm/getAll?styleId=6db5f9d8-...`），为官方字段定义而非推测：

| 类型 | 字段 | 说明 |
| --- | --- | --- |
| 扣点**率**（仅质检参考，不进结算） | LARGEAREA / BARK / INEPTMATERIAL / BAMBOOCHIPS / BAMBOOJOINT / SHAVINGS | 过大片 / 树皮 / 腐材 / 杂木片 / 竹节 / 竹屑 |
| 扣点**值**（结算口径，真正扣重） | UDEC11 / 12 / 14 / 16 / 17 / 18 / 19 / 20 / 21 | 过大片 / 木屑碎末 / 树皮树枝 / 木节 / 腐材 / 杂物 / 杂物个数 / 非合约木片 / 超大片 |
| 「量」字段（非扣点） | UDEC1 / UDEC2 | 杂物个数 / 非针叶木木片量 |

- 对账单 / 结算单的扣点列、网站详情页「质检扣点」区域统一取扣点**值**，映射集中在 `gsc_login/deduct.py` 的 `quality_deduct_values()`，抓取 / 网站 / 导出共用。
- 采用**多候选兼容**：新字段优先（UDEC11/20），旧值回退（如非合约木片 11 月在 deduct6），绝不使用存「率」的 deduct2/3/5 列。
- `UDEC1/UDEC2` 是「量」不是扣点，早期误当扣点，已修正。
- 验证：11 月基准 56 笔 392/392 全吻合；12 月新数据 UDEC11/UDEC20 正确取到。
- **结算重量 = 司磅重量 ×（1 − 总扣点 / 100）**，司磅重量取 `NETWEIGHT`（净重），56/56 验证。

核查全过程见 [`docs/_source_evidence.md`](docs/_source_evidence.md)。

### 结算价格口径

- 「含税单价」= GSC 结算价格 − 5（`SETTLE_PRICE_ADJUST = -5`）；「含税总价」= 结算重量 × 含税单价，用 `Decimal` 四舍五入保留 2 位（结算重量本身不舍入）。
- 该调整**只作用于木片结算单**；木片对账单仍用 GSC 原值。

### 统一同步

- **单写锁**：`sync_lease` 表做跨进程租约（`BEGIN IMMEDIATE` + TTL + owner 校验 + 心跳续租），保证同一时刻只有一个进程写磅单，避免定时任务与手动触发双写。
- **写边界**：`new` / `transition` 全列可写；`unsettled`（未结算兜底重抓）只允许改结算列；`backfill` 不写；源端空值 / 0 不覆盖已落库的有效值。
- **幂等**：`INSERT ... ON CONFLICT DO UPDATE`，内容无变化不写库、不涨 `data_version`。
- **留痕**：每轮写 `sync_receipt`（新增 / 变更 / 移出 / 磅单写入 / 照片 / 转结算 / 跳过 / 失败 / 耗时）；被锁拦截、同轮去重、无质检 ID、抓取失败写 `sync_skip_log`，均在面板回执条与拦截横幅可见。
- **状态跃迁审计**：`order_status_event` 记录每笔订单的状态变化（from → to）。
- **未结算兜底重抓**：每轮重抓「已有磅单但结算列为空」的订单（每轮上限 50 笔、账龄 30 天内）；**作废单不进队列**（`PREORDERSTATUS=5` 或带 `CANCELTIME` 的订单线上不会再写结算数据）。
- **刷新范围**：进行中订单比对 `PREORDERSTATUS`，对新增 / 状态变更的订单同步抓磅单字段 + 照片；「移出进行中」的订单刷全列磅单并归入「已完成」；已完成列表按批翻页（每批 2 页、连续 3 批无新增无缺口才早停）。未过磅订单尚无质检 ID 会跳过，等推进到「已入场」后下一轮自动补抓。旧的 `orders` / `completed` 两个任务已废弃，旧链接请求返回「已并入统一同步」。

### 逆向接口

**照片列表（质检 + 过磅，同一接口）**

```
POST /api/BP/EIS/v1.0/task/getFiles
body: {"billID": "<质检ID>", "tag": ""}
```

`billID` 是质检 ID，通过 `registerdata/runtime/query`（configid=`zmpykt_getInspectionIdByOrder`）用订单 ID 查得；返回 `data[]` 含 `ID`（下载 GUID）、`FileName`、`CreateTime`。

**照片下载**

```
GET /api/BP/EIS/v1.0/imagedownload/getimagefile?GUID=<ID字段值>
```

必须用 `ID` 字段下载，**不要用 `FilePath`（会 500）**。

**磅单字段（加密）**

```
POST /api/fastdweb/runtime/v1.0/MgrList/getListPage
sqlId: 6db5f9d8-7693-4efa-a79b-b2cf2da08e8b（YKT_BAMBOO_INSPECTION）
筛选: YKT_BAMBOO_INSPECTION.ID = 质检ID
```

---

## 测试

`tests/` 下是**独立可运行的脚本**（不用 pytest / unittest），分两类：

**逻辑测试**（用临时 SQLite 库造场景，不碰真实数据）：

```bash
python tests/test_deduct_mapping.py       # 扣点字段映射
python tests/test_identity.py             # 用户 ID 自动注入（无需 .env 配置）
python tests/test_sync_lock.py            # 单写锁互斥 / 过期抢占 / 身份校验
python tests/test_skip_classify.py        # 跳过原因分类 / 同轮去重 / 覆盖
python tests/test_write_scope.py          # 各来源写边界
python tests/test_voided_hidden.py        # 作废单隐藏
python tests/test_unsettled_voided.py     # 未结算队列中排除作废单
python tests/test_idempotent.py           # 幂等写入
python tests/test_unified_sync.py         # 统一同步来源分流 / 早停
```

**Golden 基准比对**（比对当前库内容与基准快照）：

```bash
python tests/test_golden.py               # 比对，返回码 0 表示通过
python tests/test_golden.py --update      # 刷新基准，仅在确认当前数据正确时用
python tests/test_golden_sensitivity.py   # 基准敏感度测试
```

> Golden 若报「有改写」，多为结算回填 / 源端修正导致基准快照较旧；确认数据无误后再 `--update`。

---

## 数据库与备份约定

主库 `gsc_orders.db` 主要表：`orders`（预约单）、`track_pound`（磅单 + photo_count）、`task_state`（任务状态）、`sync_lease` / `sync_receipt` / `sync_skip_log`（同步锁与留痕）、`order_status_event`（状态审计）。

改表结构或批量改数据前**先备份到 `logs/db-backups/`**（不要放项目根目录）：

```bash
mkdir -p logs/db-backups
cp gsc_orders.db logs/db-backups/gsc_orders.db-$(date +%Y%m%d-%H%M)-<改动简述>
```

保留最近 5 份即可；`logs/` 已在 `.gitignore` 中。根目录若出现 `gsc_orders.db-before-<功能>-<时间>` 形文件，属开发期回滚点，程序不读取，确认主库 `pragma integrity_check` 为 `ok` 且订单数 ≥ 各备份后可直接删除。

---

## 注意事项

- 对 GSC 平台**全程只读**；本地数据库与照片是唯一写入目标。
- `GSC工作台.exe` 不能脱离项目目录单独运行——服务依赖目录内的 `web/app.py` 与带 `requests / openpyxl` 的 Python 解释器。
- `.env`、`gsc_orders.db`、`images/`、`logs/`、`*.exe`、导出文件均已 gitignore，不会被误提交。
- 日志：面板写 `logs/web-<端口>.log` 或 `logs/web.log`，面板自身错误写 `logs/launcher_error.log`。
