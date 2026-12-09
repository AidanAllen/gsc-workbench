# GSC 平台数据抓取与展示

从建晖纸业 GSC 平台抓取「预约单」数据，纯 HTTP 接口实现（零浏览器），包含数据爬取、网页展示、定时刷新三大模块。

## 项目结构

```
gsc-login/
├── .env                      # 浪潮账号密码（不提交）
├── requirements.txt          # 依赖
├── launcher.py               # Windows 可视化控制面板（启停/重启/打开 Web/开机自启/托盘）
├── GSC工作台.exe             # 面板的 exe 版（scripts/build_exe.py 打包产物，不入库）
├── start.bat                 # 命令行启动服务（日志重定向到 logs/web.log）
├── scripts/                  # 开发/运维脚本
│   ├── build_exe.py          #   一键打包 exe（PyInstaller，带图标与版本信息）
│   └── start.sh              #   Git Bash / Linux 下启动服务
├── docs/                     # 文档
│   └── _source_evidence.md   #   字段与接口取值的来源核对记录
├── assets/gsc.ico            # 面板/exe/托盘图标（Q 版立绘转 9 档尺寸）
├── gsc_orders.db             # SQLite 数据库
├── images/                   # 照片（每订单一文件夹）
│   └── <订单号>/             #   质检照片 + 过磅照片
│
├── gsc_login/                # 核心库
│   ├── config.py             #   平台配置（BASE_DIR/DB_PATH/IMAGE_DIR 等）
│   ├── common.py             #   公共常量 + 凭据加载 + 列表翻页请求 + 数据库查询
│   ├── crypto_protocol.py    #   加密协议（AES-128-CBC + RSA）
│   ├── http_sso.py           #   浪潮 InspurId CAS 单点登录
│   ├── track.py              #   磅单字段 + 照片抓取核心（爬取/定时共用）
│   ├── deduct.py             #   质检扣点「值」的统一映射（抓取/网站/导出共用）
│   ├── scheduler.py          #   轻量 cron 表达式解析与调度（零依赖）
│   ├── export_excel.py       #   Excel 导出（按筛选生成木片对账单/结算单）
│   └── http_utils.py         #   Web 服务公共基类（JSON/HTML/静态文件响应）
│
├── crawler/                  # 【数据爬取】
│   ├── fetch_orders.py       #   抓预约单列表（进行中 + 已完成）
│   └── fetch_track.py        #   抓磅单字段 + 质检/过磅照片（增量）
│
└── web/                      # 【网页展示 + 测试 + 定时控制】
    ├── app.py                #   唯一 HTTP 入口（8788 端口），只负责路由
    ├── orders_service.py     #   预约单列表 / 供货跟踪数据组装
    ├── scheduler_service.py  #   定时任务执行逻辑
    ├── session_service.py    #   登录会话检测与重登
    ├── index.html            #   统一工作台「建晖 GSC 平台」（左侧导航 + iframe 切换）
    ├── orders_page.html      #   木片预约页（列表 + 预约单详情 + 电子磅单/供货跟踪）
    ├── scheduler_page.html   #   定时任务控制面板
    ├── test_page.html        #   登录状态测试页
    └── common.css            #   四个页面共用的设计变量与组件样式
```

> 分层约定：`app.py` 只解析请求、调用 service、返回响应，不写业务逻辑；
> 三个 `*_service.py` 是纯逻辑模块，不依赖 HTTP 对象，可直接 import 做测试。

## 快速开始

```bash
pip install -r requirements.txt
```

### 1. 数据爬取

```bash
# 抓预约单列表（进行中 + 已完成）
python crawler/fetch_orders.py

# 抓磅单字段 + 质检/过磅照片（增量：先同步线上「已完成」列表，
# 再对比 track_pound 只抓新增的已完成磅单，排除已抓过的）
python crawler/fetch_track.py

# 抓「进行中」订单的磅单
python crawler/fetch_track.py --group 进行中

# 只补照片（字段已入库的订单）
python crawler/fetch_track.py --only-images

# 只抓字段不抓照片
python crawler/fetch_track.py --no-images

# 不同步线上列表，直接用本地 orders 增量抓
python crawler/fetch_track.py --no-sync

# 只抓前 N 笔（调试）
python crawler/fetch_track.py --limit 5
```

### 2. 定时任务

定时任务在统一工作台的「定时任务」面板里管理（`/scheduler`），不需要单独的命令行进程：

```bash
python web/app.py                 # 启动后浏览器打开 http://127.0.0.1:8788/scheduler
```

默认任务只有一张卡片 **「统一同步」（`sync`）**，把原来的「进行中订单刷新」和「已完成磅单抓取」合并成一个任务，默认 cron `0 8-23 * * *`，可在面板里修改。

> 说明：定时刷新比对进行中订单的 `PREORDERSTATUS`，对「新增」和「状态变更」的订单，除了覆盖列表字段，还会**同步抓取磅单字段 + 照片**；「移出进行中」（转为已完成）的订单会刷全列磅单并改归组到「已完成」；已完成列表按批翻页（每批 2 页、连续 3 批无新增无缺口才早停）。未过磅（未取号/已取号）的订单因尚无质检 ID 会跳过，等状态推进到「已入场」后下一轮自动补抓。
>
> 原 `orders` / `completed` 两个任务已废弃：控制面板不再显示，旧链接请求仍返回「已并入统一同步」的提示。
>
> cron 支持 `*`、数字、范围 `a-b`、步进 `*/n`、列表 `a,b`。默认 `0 8-23 * * *` 表示每天 8:00、9:00 … 23:00 整点各执行一次（共 16 次）。
>
> **重启不丢任务**：每个任务的 `cron` 表达式和「运行/停止」开关会写入数据库 `task_state` 表。`web/app.py` 启动时自动恢复——重启前在运行的任务会自动重新拉起（日志里会出现「已按上次运行状态自动恢复」），重启前已手动停止的任务保持停止。若确实需要「干净启动」，加 `--no-restore-tasks`：
>
> ```bash
> python web/app.py --no-restore-tasks
> ```

### 3. 网页展示（只读）

```bash
python web/app.py                 # 默认 127.0.0.1:8788
```

浏览器打开 `http://127.0.0.1:8788/` 即可访问统一工作台「建晖 GSC 平台」（左侧导航切换三个面板），只读，无新增/删除/编辑。
也可双击 `start.bat` 启动（日志写入 `logs/web.log`）。

### 3.-1 可视化控制面板（推荐日常使用）

双击 **`GSC工作台.exe`** 打开图形控制面板（或双击 `launcher.py` 用源码方式启动），不用再守着一个黑窗口：

| 功能 | 说明 |
| --- | --- |
| 启动 / 停止 / 重启服务 | 面板以独立子进程方式拉起 `web/app.py --port 8788`，面板退出不影响服务 |
| 打开 Web | 浏览器直达 `http://127.0.0.1:8788/`（未运行时询问是否先启动） |
| 开机自启 | 写入 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\GSCWorkbench`，登录后自动起服务并收进托盘 |
| 托盘常驻 | 关窗即缩到托盘，右键托盘图标可直接启停/重启/打开 Web；托盘菜单「退出（服务继续运行）」可只关面板 |

约定与细节：

- **exe 只是外壳**：`GSC工作台.exe`（PyInstaller 单文件，`--windowed` 无控制台，12 MB）用 `scripts/build_exe.py` 打包，内置 Python 3.14 + tkinter；**Web 服务仍用项目目录下那个装了 `requests/openpyxl` 的解释器**，所以 exe 必须放在项目根目录使用。重新打包：`python scripts/build_exe.py`（产物在根目录，`build/`、`dist/`、`*.exe` 已 gitignore）。
- **接管已有服务**：若服务是 `start.bat` 起的（端口已被占用），面板打开后会直接显示「运行中 + PID」，停止/重启照常可用，不必先关黑窗口。
- **日志被占用自动降级**：`start.bat` 用 `>>` 重定向会独占 `logs/web.log`，此时面板启动改用 `logs/web-<端口>.log` 并在面板里提示，日志区自动跟随切换。
- **解释器自动探测**：被拉起的服务解释器按 `start.bat` 的顺序挑，校验 `requests + openpyxl` 可用后使用，也可用环境变量 `GSC_PYTHON` 指定；打包版会跳过 exe 自身。若没有 exe，也可以 `pythonw launcher.py` 直接用源码启动（需该解释器带 tkinter）。
- **托盘图标找不到**：Win11 默认把新图标收进任务栏 `^` 溢出区，拖动即可固定到任务栏。
- 面板自绘 UI（`RoundButton` / 矢量图标），只依赖标准库，不需要 `pip install` 任何东西。
- **应用图标** `assets/gsc.ico`：来自 Q 版立绘 `huaban-1935350647.png`（已抠好透明底），按内容包围盒补成正方形（留 6% 边距）后生成 9 档尺寸（16/20/24/32/40/48/64/128/256，BMP-in-ICO；系统 `LoadImage` 各档实测可加载），同时嵌入 exe 资源与托盘/窗口图标。若删掉该文件，面板会退回内置代码画的占位图标，不会报错。面板启动失败会写 `logs/launcher_error.log` 并弹窗（无控制台也能看到原因）。
- 命令行参数：`--start`（打开面板并立即启动服务）、`--tray`（静默进托盘，开机自启走这个）、`--port 9000`（换端口）。

### 3.0 界面与共用样式

- 工作台侧边栏品牌为「建晖 GSC 平台」，三个子页面顶部通栏为「建晖 GSC 平台 · 木片预约 / 定时任务 / 接口测试」。
- `web/common.css` 是四个页面共用的设计变量（配色/圆角/阴影）与组件样式（顶部通栏、容器、页头、按钮、卡片/表单、状态标签、空态/加载态、基础响应式），各页面只保留专属样式；调整视觉只需改这一个文件。三个面板的 `.container` / `.wrap` 统一限宽 1040px，切换导航时内容左右边缘不跳动；改宽度只改这一处。
- 子页面通过 `window.self !== window.top` 检测是否被 iframe 嵌入：嵌入工作台时给 `<html>` 加 `embedded` 类、隐藏自带通栏（避免与外层品牌重复），独立访问时保留完整通栏。
- 木片预约列表为 CSS Grid 横向排序（按行从左到右），响应式 1/2/3 列（统一 1040px 内容列后固定 3 列，4 列每列仅 240px 过窄）；预约单详情与电子磅单为分区卡片布局，进入子页面时隐藏列表页通栏、只保留一条返回标题栏。
- 定时任务面板响应式：≤560px 手机（统计 2×2、元信息「左标签右值」、主操作按钮整行、cron 输入 16px 防 iOS 聚焦缩放、日志面板全屏、底部 44px 触控高）、561–1023px 平板单列、≥1024px 桌面（页头 / 统计条 / 任务卡 / 底部提示统一限宽 1040px、左右边缘对齐；只有一张任务卡时详情与日志并排，日志面板随卡片高度填充并底部渐隐）。工作台外壳用 `100dvh` 适配手机地址栏，导航三项在 360px 宽度内一屏放下。

### 3.1 导出 Excel（按筛选）

页面右上角有两个导出按钮，都会把**当前筛选条件**下的全部数据导出（导出范围 = 当前 tab + 状态 chip + 品类 + 搜索关键词 + 入场日期范围，一次导全量，不受分页影响）。

搜索框支持：**单号**（预约单 bill_code，YKTPre…）、**流水号**（磅单 sno，MP…）、车牌、司机、供应商；输入后按最新内容自动重查，不受上一次请求未完成影响。

**①「⬇ 导出 Excel」= 木片对账单**（复刻 工作簿1.xlsx）
- 标题合并、21 列表头（序号 + 交易时间…备注）、明细、合计、送货/收货签名区，宋体 + 细边框
- 合计行只对「司磅重量 / 结算重量 / 销售含税总价」三列求和
- 未过磅订单也占一行，重量类留空

**②「⬇ 导出对账单」= 木片结算单**（复刻 木片结算单（2026.11.30）.xlsx）
- 标题「木片结算单（结算期）」、甲乙双方信息、合同编号、结算日期、21 列表头、明细、本期合计、需方/供方盖章 + 经办人 + 部门审核 + 日期
- 列：序号/交易时间/车牌号/品名/司磅重量/总扣点/水分/结算重量/含税单价/含税总价/非合约木片/过大片/木屑/树皮/木节/腐材/杂物/单号/已支付进度款/还应支付/备注
- 合计行对「司磅重量 / 结算重量 / 含税总价 / 已支付进度款 / 还应支付」五列求和
- 「已支付进度款」「还应支付」留空（现场手填）；甲乙双方、合同编号按模板写死
- 价格口径：「含税单价」= GSC 结算价格 − 5（`SETTLE_PRICE_ADJUST`）；「含税总价」= 结算重量 × 含税单价，四舍五入保留 2 位小数（Decimal 精确运算；结算重量本身不舍入）。①「木片对账单」不受影响，仍是 GSC 原值

接口：`GET /api/export?...&format=settlement`（`format` 缺省或 `duizhang` 为对账单，`settlement` 为结算单）

### 3.2 质检扣点口径（重要）

字段来源已通过**登录 GSC 抓取表单设计元数据**核实（接口
`/api/fastdweb/runtime/v1.0/MobileForm/getAll?styleId=6db5f9d8-7693-4efa-a79b-b2cf2da08e8b`），
以下为官方 label 定义，非推测：

| 类型 | 字段 | 官方名称 |
|------|------|------|
| 扣点**率**（仅质检参考，不进结算） | LARGEAREA / BARK / INEPTMATERIAL / BAMBOOCHIPS / BAMBOOJOINT / SHAVINGS | 过大片/树皮/腐材/杂木片/竹节/竹屑 |
| 扣点**值**（结算口径，真正扣重） | UDEC11 / UDEC12 / UDEC14 / UDEC16 / UDEC17 / UDEC18 / UDEC19 / UDEC20 / UDEC21 | 过大片/木屑碎末/树皮树枝/木节/腐材/杂物/杂物个数/非合约木片/超大片 |
| 「量」字段（非扣点） | UDEC1 / UDEC2 | 杂物个数/非针叶木木片量 |

**注意**：`UDEC1`/`UDEC2` 是「量」不是扣点。早期误把它们当过大片/非合约扣点，
因 11 月基准中这几列恒为 0 才未暴露；源码核查后已修正。

- 对账单/结算单的 7 个扣点列、网站详情页「质检扣点」区域，统一取扣点「值」。
- 统一映射在 `gsc_login/deduct.py` 的 `quality_deduct_values()`，抓取/网站/导出共用。
- 采用**多候选兼容**：新字段优先（UDEC11/20），旧值回退（如非合约木片 11 月在 deduct6），
  绝不使用存「率」的 deduct2/3/5 列。
- 验证：11 月基准 56 笔 392/392 全部吻合；12 月新数据 UDEC11/UDEC20 正确取到。
- 计算公式（56/56 验证）：**结算重量 = 司磅重量 × (1 − 总扣点/100)**，司磅重量 = NETWEIGHT（净重）。

### 4. 登录状态测试

统一工作台已内置，无需单独启动：浏览器打开 `http://127.0.0.1:8788/test`，可测试：
- 会话状态（已登录/已失效）+ 用户信息（账号/名称/组织/租户/手机）
- 「刷新登录状态」：检测会话，失效则自动走浪潮 SSO 重登
- 「强制重登」：无论是否有效都重走一遍 SSO 登录
- 接口探测：websession / userinfos / authenstrategies 等

## 关键接口（已逆向）

### 照片列表（质检照片 + 过磅照片，一个接口）

```
POST /api/BP/EIS/v1.0/task/getFiles
body: {"billID": "<质检ID>", "tag": ""}
```

- `billID` = 质检 ID，通过 `registerdata/runtime/query`（configid=`zmpykt_getInspectionIdByOrder`）用订单 ID 查得
- 返回 `data[]`，关键字段：`ID`（下载 GUID）、`FileName`、`CreateTime`

### 照片下载

```
GET /api/BP/EIS/v1.0/imagedownload/getimagefile?GUID=<ID字段值>
```

用 `ID` 字段下载（**不要用 `FilePath`，会 500**）。

### 磅单字段（加密）

```
POST /api/fastdweb/runtime/v1.0/MgrList/getListPage
sqlId: 6db5f9d8-7693-4efa-a79b-b2cf2da08e8b（YKT_BAMBOO_INSPECTION）
筛选: YKT_BAMBOO_INSPECTION.ID = 质检ID
```

## 同步机制（统一同步）

- **单写锁**：`sync_lease` 表做跨进程租约（`BEGIN IMMEDIATE` + TTL + owner 校验 + 心跳续租），保证同一时刻只有一个进程写磅单，避免定时任务与手动触发双写。
- **写边界**：`new`/`transition` 全列可写，`unsettled`（未结算兜底重抓）只允许改结算列，`backfill` 不写；源端空值/0 不覆盖已落库的有效值。
- **幂等**：`INSERT ... ON CONFLICT DO UPDATE`，内容无变化不写库、不涨 `data_version`。
- **留痕**：每次运行写 `sync_receipt`（新增/变更/移出/磅单写入/照片/转结算/跳过/失败/耗时），被锁拦截、同轮去重、无质检 ID、抓取失败写 `sync_skip_log`，均在控制面板回执条与拦截横幅可见。
- **状态跃迁审计**：`order_status_event` 记录每笔订单的状态变化（from → to）。
- **未结算兜底重抓**：每轮重抓「已有磅单但结算列为空」的订单（每轮上限 50 笔、账龄 30 天内）。**作废单不进队列**：订单 `PREORDERSTATUS=5` 或带 `CANCELTIME`（作废时间）的，线上不会再写结算数据，重抓不到结果，直接排除。

## 配置

见 `.env`（**仅存本地，已在 .gitignore 中排除，切勿提交或外发**），示例：

```
INSPUR_USERNAME=<浪潮账号手机号>
INSPUR_PASSWORD=<浪潮账号密码>
GSC_CREATOR_ID=<GSC 当前用户 ID，用作请求体 userId / userToken>
# 可选：GSC_USE_PROXY=1 表示请求走系统/环境代理。默认直连（从带 HTTP_PROXY 的终端
# 启动时若走本机代理，单张照片可拖几分钟甚至 502，一轮刷新会像卡死）
```

状态码映射：`PREORDERSTATUS` 1=未取号 2=已取号 3=已入场 4=已完成（进行中=[1,2,3,7]，已完成=[4,5,6]）。

## 说明

- 全程只读，不新增/删除/编辑 GSC 数据。
- 依赖 `requests`（抓取）+ `openpyxl`（导出 Excel），无需浏览器/CDP。
- 数据库 `gsc_orders.db`：`orders`（预约单）、`track_pound`（磅单 + photo_count）。

### 数据库改动前先备份（约定）

改表结构或批量改数据前，**先把库备份到 `logs/db-backups/`**（不要放在项目根目录）：

```bash
mkdir -p logs/db-backups
cp gsc_orders.db logs/db-backups/gsc_orders.db-$(date +%Y%m%d-%H%M)-<改动简述>
```

- 保留最近 5 份即可，更早的可以归档或删掉；`logs/` 已在 `.gitignore` 里，不会污染仓库。
- 历史备份若出现在根目录，形如 `gsc_orders.db-before-<功能>-<时间>`，可直接删——这类文件只是开发期的回滚点，程序不会读取（代码里没有任何对它们的引用）。
- 判断能否清理的依据：主库 `pragma integrity_check` 为 `ok`，且订单数 ≥ 各备份。
