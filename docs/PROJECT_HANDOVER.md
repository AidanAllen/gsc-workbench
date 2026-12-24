# GSC 工作台 · 项目交接与恢复指南

> **用途**：把分散在多次会话中的改动与决策沉淀到仓库内。换电脑后 clone 仓库，照本文档即可独立恢复使用，不依赖聊天记录或本机记忆。
> **覆盖时间**：2026-12-06 ~ 2026-12-19（归档整理 2026-12-24；逐日时间线见 [`SESSION_ARCHIVE.md`](SESSION_ARCHIVE.md)）
> **仓库**：https://github.com/AidanAllen/gsc-workbench （旧地址 `AidanAllen/gsc-login` 会自动跳转）
> **一句话定位**：GSC 木片预约数据工作台——纯 HTTP 抓取预约单 / 磅单 / 质检与过磅照片，本地 SQLite 存储，网页展示 + 定时同步 + 对账单/结算单 Excel 导出，附 Windows 可视化面板。

---

## 1. 换电脑恢复清单（按顺序照做）

1. **克隆仓库**

   ```bash
   git clone https://github.com/AidanAllen/gsc-workbench.git
   cd gsc-workbench
   ```

   > 仓库名是 `gsc-workbench`，克隆下来的本地文件夹可自行改名，不影响运行。

2. **准备 Python**：需要 Python 3.8+。服务侧必须有 `requests` / `openpyxl` / `pycryptodome` 三个包；若要用源码方式启动面板（在项目根执行 `pythonw scripts\launcher.py`），该解释器还需带 `tkinter`。用 exe 启动面板则不需要本地 `tkinter`。

3. **装依赖**

   ```bash
   pip install -r requirements.txt
   ```

   若 pip 拉不到包（本机曾遇到走代理失败），可手动下载 wheel 后 `pip install --no-index --no-deps <wheel文件>`，wheel 文件名必须带版本号。

4. **配置凭据**：把 `.env.example` 复制为 `.env`，只需填两项：

   ```ini
   INSPUR_USERNAME=<浪潮账号手机号>
   INSPUR_PASSWORD=<浪潮账号密码>
   GSC_BASE_URL=<GSC 平台地址，如 http://gsc.example.com:3905>
   ```

   **用户 ID 无需填写**：登录后自动从 GSC `userinfos/data` 接口获取。`GSC_USE_PROXY` 留空即直连（推荐）；需要代理时直接填地址（如 `http://127.0.0.1:7890`）。
   > 导出相关可选配置（不填则用通用占位）：`GSC_SETTLE_BUYER_SHORT` / `GSC_SETTLE_MILL_SHORT`（结算单文件名里的需方 / 纸厂简称）、`GSC_DELIVERY_BUYER` / `GSC_DELIVERY_ADDR`（每日送货单抬头）。
   > `.env` 含明文密码，已被 `.gitignore` 排除，**切勿提交或外发**。

5. **启动**（任选其一）

   - 面板（推荐）：双击项目根目录的 `GSC工作台.exe`，点「启动服务」或「打开 Web」。
   - 命令行：`python web/app.py --port 8788`，浏览器访问 `http://127.0.0.1:8788/`。

6. **登录**：首次或会话失效时，在网页「接口测试」面板点「刷新登录状态」重走 SSO。`/api/status` 返回 `valid:false` 就是会话失效的表现，抓新数据前必须先登录。

7. **首次同步**：新环境数据库和照片目录为空，在「定时任务」面板对「统一同步」点「立即执行」，跑一轮抓取数据。

8. **验证**：各页面（工作台 / 木片预约 / 完成对账 / 定时任务 / 供应商配置 / 用户管理 / 接口测试）均返回 200；跑一次 `python tests/test_identity.py` 等逻辑测试确认依赖完整。

---

## 2. 哪些东西不在仓库里（换电脑必须重新生成）

仓库只存源码、文档与工具脚本。以下均为本地产物或敏感数据，`.gitignore` 已排除（`data/` 放数据库 / 日志 / 凭据，项目根 `images/` 放照片，本机与 Docker 挂载卷布局一致；旧版本散落在项目根的同类数据由 `gsc_core/storage.py` 首次启动自动归位，`data/images/` 也会搬回 `images/`）：

| 项目 | 说明 | 换电脑后 |
|---|---|---|
| `.env` | 浪潮账号密码、平台地址与导出业务名称 | 按第 1 节第 4 步新建 |
| `data/gsc_orders.db` | 业务数据库 | 空库，跑统一同步抓取 |
| `images/` | 磅单 / 质检 / 驾驶证照片（数千张，约 2.6GB） | 随同步逐步下载 |
| `data/logs/` | 运行日志、工作台账号 / 会话 / RSA 密钥、数据库备份归档 | 自动创建 |
| `data/session_cookie.json`、`data/.gsc_cookie_key` | GSC 登录 Cookie（密文）与加密密钥 | 重新登录自动生成 |
| `*.xlsx` | 导出示例与对账单 | 页面按需导出 |

`tests/fixtures/golden_snapshot.json`（数据基准快照，含真实磅单数据）**不入库**（已加入 `.gitignore`）；本机有数据库后执行 `python tests/test_golden.py --update` 生成。

---

## 3. 环境与运行注意事项（踩坑换来的经验）

| 现象 | 原因 | 处理 |
|---|---|---|
| 面板能弹出但点「启动」失败 | exe 只是面板外壳；服务依赖项目目录内的 `web/app.py`、`gsc_core/`，以及外部装了依赖的 Python | 不要把 exe 单独拷出目录；用完整项目目录 |
| 两个 Python 分工 | 本机 `Python 3.14` 有 `tkinter` 但没有 `openpyxl`；WorkBuddy 内置 `3.13.12` 有 `requests/openpyxl` 但没有 `tkinter` | 面板跑 3.14（或 exe 内嵌），服务跑带依赖的解释器；`find_server_python()` 按 `start.bat` 顺序探测 |
| 同步极慢、照片每张拖几分钟、偶发 502 | 终端注入了 `HTTP_PROXY` 环境变量，GSC 请求走了本机代理 | `http_sso._new_session()` 默认 `trust_env=False` 直连；确需代理才在 `.env` 的 `GSC_USE_PROXY` 填代理地址（如 `http://127.0.0.1:7890` / `socks5://127.0.0.1:7890`） |
| 服务进程莫名消失 | 从 agent 后台会话启动的进程会随会话结束被回收 | 自己双击 exe，或勾「开机自启」，不要依赖后台会话 |
| 8788 端口被占用 | 外部自动化脚本也会拉起服务 | 重启前先查端口占用，避免双进程导致定时任务跑两遍 |
| `.bat` 中文乱码、`xxx 不是内部命令` | Windows cmd 按 GBK 逐行读，UTF-8 中文被拆断 | bat 用纯 ASCII 英文提示 + CRLF；`start.bat` 已按此处理 |
| git 提交报 `LF will be replaced by CRLF` | Windows `core.autocrlf=true` | `.gitattributes` 已统一：`.py`/`.sh`/`.md`/requirements/`.env.example` 为 LF，`.bat` 为 CRLF，图片/数据库/exe 为 binary |
| GitHub 附件中文名被改成 `GSC.exe` | 平台会自动重命名含非字母数字字符的附件名，PATCH 改名同样被过滤 | 分发附件用纯 ASCII 文件名，中文说明放 label / 正文 |

---

## 4. 改动总览（按主题）

### 4.1 登录与接口逆向（12-06）
- 摸清 GSC（用友 GSP/RTF 云平台）登录流程：密码登录与浪潮 InspurId CAS SSO 两条路径，最终采用**纯 HTTP SSO**，脱离浏览器与 CDP 代理。
- 逆向 `getListPage` 加密：AES-128-CBC + RSA 加密密钥，请求头 `Idp-Content` / `Idp-Header` / `FContext`。
- 会话失效判定（`websession` 401/403）、`routerRedirect` 302 处理、CAS 表单 `execution` token、TGC Cookie 残留导致重登失败等坑均已修复。

### 4.2 数据抓取与入库（12-06）
- 预约单列表、电子磅单、质检 / 过磅 / 驾驶证照片全量抓取；状态映射 `PREORDERSTATUS` 1=未取号 2=已取号 3=已入场 4=已完成。
- 的照片列表接口 `task/getFiles`（`billID` 传质检 ID 取磅单照片、传订单 ID 取驾驶证照片）；下载用返回的 `ID` 而非 `FilePath`。
- 数据库 `data/gsc_orders.db`：`orders` + `track_pound`，照片按 `images/{订单号}/` 存放（项目根 `images/`，与 `data/` 分开）。

### 4.3 Web 工作台与前端（12-06 ~ 12-08）
- 统一后端 `web/app.py`（端口 8788），多面板：木片预约 / 完成对账 / 定时任务 / 接口测试 / 供应商配置 / 用户管理，iframe 切换。
- 木片预约页：卡片瀑布流 → CSS Grid 横向排序；筛选栏按 tab 动态渲染；入场日期改为「📅 图标 + 弹窗内选区间」（业务最终认可的形态）。
- 共用样式 `web/common.css`：四页视觉统一，内容列 1040px，iframe 内隐藏自带通栏；定时任务页响应式适配手机 / 电脑。
- 品牌统一为「GSC 平台」。

### 4.4 Excel 导出（12-07）
- 两种格式：`木片对账单`（按钮「导出下游对账单」）与 `木片结算单`（按钮「导出上游对账单」），均按当前筛选条件导出，版式复刻客户模板。
- **下游对账单附加表（12-24，对照 `2…对账单.xlsx`）**：主表 sheet 名 `对账单`（A2 为动态数组公式 `=_xlfn.VSTACK(_xlfn.HSTACK("序号",松木!A2:T2), 松木明细块, 杂木明细块, 桉木明细块, 合计行)`，覆盖 `A2:U{3+n}`；行序 松木→杂木→桉木→其它品名，明细下一行即合计、无备用空行与签名区；除 A2 外其余单元格不写值（保留样式与边框），`calcPr.fullCalcOnLoad=1`；保存后给 A2 补 `cm="1"`、`t="str"` 并注入 `xl/metadata.xml`（XLDAPR）+ workbook rels + Content_Types，否则 WPS/Excel 会把区域当旧式数组公式逐格显示公式；只存在一种品类时公式只引用该品类表，其它品名用数组常量嵌进 VSTACK）；其后追加品类表 `松木` / `杂木` / `桉木`（主表去掉序号列，含备用空行 + 合计 E/H/J + 签名区；销售含税总价 J 列写公式 `=H*I`，缺重量/单价行留空）与每日送货单 `松 mm.dd` / `杂 mm.dd` / `桉 mm.dd`（E7=`E9`、E9 引用发货日期 `B{行}`；明细至少 5 行、合计行 = max(11+n,16)、发货日期 = 合计行+4）。品类按品名关键字（含「松木」/「杂木」/「桉木」）识别，数据里没有的品类不建任何表。
- **命名陷阱**：按钮名与产物名不一致，见上。
- 结算单价格口径含税单价 = GSC 结算价格 + `SETTLE_PRICE_ADJUST`（-5）；含税总价 J 列导出为公式 `=ROUND(H行*I行,2)`（未结算行留空）；A 列序号写 `=ROW()-4`；甲方名称 / 合同说明从 A2、A3 起；交易时间 B 列与 L3 结算日期写日期值并设 `yyyy/MM/dd` 格式；A、E–Q、S–T 列常规格式，R 列宽 16 字符。
- 导出上游对账单（结算单）文件名：`（供方简称-需方-纸厂）yyyy.mm.dd - yyyy.mm.dd 木片结算单.xlsx`（单日为单日期；需方 / 纸厂简称在 `.env` 配置，未配置用通用占位）；供方简称取供应商配置的「简称」字段，未填退回公司全称。
- 导出下游对账单（木片对账单）文件名：`{需方公司全称}yyyy.mm.dd-yyyy.mm.dd对账单.xlsx`（如 `示例客户有限公司2026.12.13-2026.12.20对账单.xlsx`，单日只写一个日期）。

### 4.5 质检扣点口径（12-07 起反复修正，12-12 定稿）
- GSC 磅单有「率」（LARGEAREA/BARK 等，仅质检参考）与「值」（UDEC 系列，结算口径）两套字段，旧版误把「率」写进扣点列，经多轮对账才定位。
- 最终权威依据来自 GSC 表单设计元数据 `MobileForm/getAll` 的控件 label，而非猜测。
- 口径统一到 `gsc_core/deduct.py` 单一来源，抓取 / 网站 / 导出三处共用，禁止各自内联。
- **12-12 定稿（对账单 vs 质检扣点分开）**：用官方对账单逐列比对钉死——对账单「非合约木片」列取 `UDEC2`（非针叶木木片量），质检扣点「非合约木片扣点」取 `UDEC20`。故新增 `statement_deduct_values()`（对账单口径）与 `quality_deduct_values()`（质检口径）分离。
- 详见 README「质检扣点口径」节、`docs/_source_evidence.md` 与 `docs/EXPERIENCE.md`。

### 4.6 定时任务与统一同步（12-06 ~ 12-08）
- 定时任务从 `time.sleep` 轮询改为 cron 调度（`0 8-23 * * *`）；任务开关与 cron 持久化到数据库，重启自动恢复。
- 日志持久化 + 倒序展示 + 历史分页。
- **统一同步**（替换原 `orders` / `completed` 双任务）：五段式流程——拉进行中全量 → 比对 new/changed/removed 并写状态事件 → 分派抓取（含「移出进行中」按 transition 处理）→ 已完成按批翻页早停 → 未结算兜底重抓 + 写回执。
- 配套：跨进程单写锁（`sync_lease`，TTL 30 分钟）、写边界白名单、幂等 UPSERT、跳过原因留痕、回执条与拦截横幅。

### 4.7 删除单 / 作废单隐藏（12-08 ~ 12-09）
- 线上被物理删除的未取号单：加 `deleted` 列，同步时按单号回查，查不到则打标隐藏（线上再出现会自动恢复）。
- 作废单（`PREORDERSTATUS` 5=预约作废、6=过号作废）：加 `voided` 列，列表 / 统计 / 导出统一过滤，本地记录保留可追溯。
- 未结算重抓队列排除作废单，避免永远重抓。

### 4.8 可视化面板与 exe（12-09）
- `launcher.py`：tkinter 自绘 UI + ctypes 托盘，运行 / 停止 / 重启 / 打开 Web / 开机自启 / 单实例。
- 用 PyInstaller 打包为 `GSC工作台.exe`（onefile，内嵌 UI 用 Python）；图标为用户提供的透明 PNG 生成的 9 档 ICO，窗口 / 托盘 / exe 共用。
- 只保留 exe 作为启动入口，已移除 `启动面板.bat`；构建脚本在 `scripts/build_exe.py`。

### 4.9 仓库工程化（12-09）
- 根目录整理：脚本归入 `scripts/`、文档归入 `docs/`；新增 `.gitattributes` 统一换行。
- README 重写为使用者视角结构；`requirements.txt` 补上遗漏的 `pycryptodome`。
- GitHub 仓库改名 `gsc-login` → `gsc-workbench`；更新 About 描述与 topics。
- 发布 Release `v1.0.1`，唯一附件 `GSC-Workbench-v1.0.1-full.zip`（完整可运行包）。

### 4.10 用户 ID 自动获取（12-09）
- 新增 `gsc_core/identity.py`，登录成功后从 `userinfos/data` 取 `userInfo.id` 注入；抓取侧与加密侧统一动态读取。
- `.env` 不配置用户 ID：登录后自动获取并写入本地库 `gsc_session.creator_id`（`gsc_core/identity.py`），进程重启后从库回填。
- 新增 `tests/test_identity.py`。

### 4.11 登录门禁、供应商配置与移动端（12-10）
- 工作台独立账号体系：`web/auth_service.py`（PBKDF2 加盐哈希 + `data/logs/auth.json`）、Cookie 会话（`data/logs/sessions.json`）+ IP 绑定 + 记住我 30 天。
- 角色权限（admin/user）：普通用户只能访问木片预约页；管理员可访问用户管理/供应商配置。
- 上游供应商配置（`gsc_core/common.py` suppliers/supply_type_config 表）：公司名、简称（导出文件名引用）、供货类型（先货后款/先款后货）、单价减价（可自定义金额）、购销合同编号、图标字。
- 导出弹窗选供应商决定结算单乙方名与减价；结算单「第 X 期」文案 + 合同编号可配置。
- 客户名/乙方名脱敏：从硬编码改为会话接口 `userinfos/data` 动态获取 + 本地 `gsc_session` 表缓存。
- 固定业务名称 / 平台地址 / 合同号脱敏外置（12-24）：结算单需方与纸厂简称、送货单收货单位与地址、兜底合同号、平台基础地址统一从 `.env` 读取，源码/测试/文档只保留通用占位。
- 管理员密码重置脚本 `scripts/reset_admin_password.py`。
- 目录重命名 `gsc_login` → `gsc_core`。

### 4.12 页面字段对齐官方 + 对账单口径修正（12-12）
- 供货跟踪页 / 预约单详情页的字段 label、展示顺序、显隐条件 1:1 复现 GSC 官方（权威依据 = `MobileForm/getAll` 的 `ControlConfig.label` + `LayoutConfig.childs` + `express.hide`）。
- 空值显示空白（去掉「—」占位），与官方「空即空」一致。
- **对账单扣点取值修正**：官方对账单「非合约木片」列 = `UDEC2`，项目原取 `UDEC20` 导致导出全错；新增 `statement_deduct_values()` 独立口径 + 全量重抓 212 笔磅单补齐 UDEC2/UDEC12。
- 日期筛选用 `date_type="pound"`（磅单日期）对齐官方对账单。

### 4.13 安全加固与导出增强（12-12，v1.2.0）
- 登录安全：密码 RSA-OAEP/SHA-256 密文传输（`/api/auth/pubkey`）、两级防暴力破解锁定（`data/logs/auth_lockout.json`）、敏感写接口限流、CORS 收紧、Cookie `Secure` 随 `X-Forwarded-Proto` 动态开启、会话凭据 AES-256-GCM 加密（`gsc_core/dpapi.py`）、`/api/diag/headers` 头透传诊断 + `docs/DEPLOY_CHECKLIST.md`。
- 会话管理：在线/有效登录会话合并列表、按会话踢出；同一账号最多 3 台并发（超出挤掉最早登录，`reason=evicted`）。
- 导出增强：结算单表头日期跟随筛选范围、磅单日期必填 + 字段级内联错误、无数据提示不下发空 Excel、空明细写 0 修复 WPS 公式告警、弹窗复用自定义区间日历（未来日期禁用）。
- 其他：`query_orders` 筛选下推 SQL + LIKE 通配符转义；切回木片预约自动刷新并防闪烁；iframe 不可见时停轮询；作废单/删除单口径在 12-09 隐藏基础上调整为**作废单计入展示**（`query_orders` / `db_stats` 只过滤 `deleted=0`，对齐线上「已完成」Total）。
- 提交 `07656b6`、`3a835c2`（v1.2.0）、`3b2616e`。

### 4.14 多端会话与踢出修正（12-12 续，随 v1.3.0 提交）
- 同账号最多 3 台并发（`MAX_SESSIONS_PER_USER`），被挤设备跳登录页提示「已被挤下线」；会话标识 `sid`（token 哈希前 10 位）对外展示，踢出按会话而非按用户名——**同账号其他设备（含自己的另一台）也能踢**，仅当前会话不可踢。
- 会话头像取昵称首字；用户列表/会话列表手机端卡片化无横向溢出。
- 新增 `tests/test_auth_sessions.py`（9 项）。

### 4.15 运行环境自愈（12-19）
- WorkBuddy 内置 Python 3.13.12 被重装清空 `site-packages` → HTTPS 报 `certifi cacert.pem` 无效；服务改用系统 Python 3.14 并补装 `openpyxl`。
- `start.bat` 改为按 `GSC_PYTHON` → WorkBuddy 3.13.12 → PATH python → Python314 顺序校验 `import requests, openpyxl` 后选择解释器，与 `launcher.py` 同策略。

### 4.16 完成对账与下游对账单重构（12-24，v1.3.0）
- 新增「完成对账」页（`web/reconcile_page.html` + `web/reconcile_service.py` + `gsc_core/reconcile.py`）：导出日志 `reconcile_export_log` 与逐日已对账标记 `reconcile_mark_day`（按日单表、上下游不区分，旧版分方向表与缺列旧表自动迁移）；标记支持自选对账日期 `reconciled_on`，默认展示态、仅编辑态可选日期；日历格显示「已」与对账日期小字；普通用户也可访问。
- 木片预约「已完成」tab 新增「全部 / 已对账 / 未对账」筛选（按磅单日期是否在已标记日期集合内判断），导出不随该筛选收窄。
- 下游对账单新增加品类表（松木 / 杂木 / 桉木，按数据实际出现建表）与每日送货单（`松 mm.dd` 等），主表 `对账单` 由 A2 动态数组公式驱动；上游结算单版式微调（A2/A3 甲方信息、`=ROW()-4` 序号、`=ROUND(H*I,2)` 总价、日期值格式、常规格式列、R 列宽 16）；供应商新增「简称」字段用于文件名；导出弹窗日期自动带入列表磅单筛选并显示 `mm.dd`。
- 代码清理与脱敏：删除未引用的旧函数 / 常量 / 导入，合并重复的列宽与日期范围逻辑；真实公司名、平台域名、合同号、车牌、单号移出源码 / 测试 / 文档，运行时值移入 `.env`；golden 真实快照移出版本跟踪。

---

## 5. 关键技术决策（除非有依据，不要推翻）

| 决策 | 内容 |
|---|---|
| 扣点口径单一来源 | 只改 `gsc_core/deduct.py`；`DEDUCT_FIELDS` 含 `MAPPING_VERSION`，口径变更须 +1 并同步改 `test_deduct_mapping.py`、补回归用例 |
| 对账单 vs 质检扣点分离 | 对账单「非合约木片」取 `UDEC2`（`statement_deduct_values`），质检扣点「非合约木片扣点」取 `UDEC20`（`quality_deduct_values`），两者不可混用 |
| 日期筛选口径 | 导出对账单一律用磅单日期（`date_type="pound"`），不是录单日期 |
| 金额计算 | 一律用 `Decimal` + `ROUND_HALF_UP`，**不要用 float `round()`**（会少算 1 分） |
| 司磅重量 | = 净重 = 毛重 − 皮重 = `NETWEIGHT` 裸字段；`SOURCEID_NETWEIGHT` 是结算净重，不要混用 |
| 统一同步 | 五段式 + 单写锁 + 写边界 + 幂等 + 回执；`orders`/`completed` 是 deprecated 别名，启动会被拒绝 |
| 数据唯一键 | `(order_id, sno)`；`bill_code` 与车牌只作校验 / 可就地更新字段 |
| 隐藏而非删除 | 删除单 / 作废单保留本地记录、打标隐藏，便于追溯 |
| 代码分层 | 改业务逻辑只动 `*_service.py` 或 `gsc_core/`，`web/app.py` 只做路由 |
| 用户身份 | 登录后自动获取，全局单一来源 `identity.py`，禁止别处缓存一份 |
| 敏感配置外置 | 平台地址、结算单需方/纸厂简称、送货单抬头、兜底合同号走 `.env`；源码/测试/文档只留占位与示例数据；真实 golden 快照不入库 |
| 对账标记 | 按日单表、上下游不区分；导出日志按上游/下游方向记录；普通用户可使用「完成对账」页面及其接口 |

---

## 6. 测试体系

`tests/` 是**独立脚本**（非 pytest / unittest），用 `python tests/xxx.py` 单跑，靠 `check()` + 退出码判定，需用带 `requests/openpyxl` 的解释器。

**15 个纯逻辑测试**（临时库 / 占位数据，不碰生产库）：

```bash
python tests/test_deduct_mapping.py      # 扣点字段映射契约
python tests/test_identity.py            # 用户 ID 自动注入
python tests/test_proxy.py               # GSC_USE_PROXY 代理地址解析
python tests/test_date_filter.py         # 日期筛选口径（录单 / 磅单）
python tests/test_auth_sessions.py       # 多端会话上限 / 按会话踢出
python tests/test_settlement_layout.py   # 结算单版式 + 导出文件名 + 供应商简称
python tests/test_statement_sheets.py    # 下游对账单附加表：松木/杂木/桉木品类表 + 每日送货单 + 单品类判断
python tests/test_reconcile.py           # 完成对账：导出日志 / 已对账日期标记 / 旧表迁移
python tests/test_sync_lock.py           # 单写锁互斥 / 过期抢占 / 身份校验
python tests/test_skip_classify.py       # 跳过原因分类 / 同轮去重
python tests/test_write_scope.py         # 各来源写边界
python tests/test_voided_hidden.py       # 作废单隐藏
python tests/test_unsettled_voided.py    # 未结算队列排除作废单
python tests/test_idempotent.py          # 幂等写入
python tests/test_unified_sync.py        # 统一同步来源分流 / 早停
```

**3 个 golden 基准测试**（比对生产库与 `tests/fixtures/golden_snapshot.json`）：

```bash
python tests/test_golden.py               # 比对，返回码 0 表示通过
python tests/test_golden.py --update      # 刷新基准，仅在确认当前数据正确时用
python tests/test_golden_sensitivity.py   # 基准灵敏度双向验证
```

基准语义：**只增不减、不被改写**——记录丢失 / 字段清空 = 失败；字段被改写 = 警告需人工确认；空值回填 / 新增记录 = 正常放行。

> 基准快照含真实业务数据，已加入 `.gitignore` 不入库；首次在本机执行 `python tests/test_golden.py --update` 生成。

> 项目**没有 CI / 自动化入口**，测试不会自动跑，改动后需手动执行。

---

## 7. 数据库与备份约定

- 改表结构或批量改数据**前先备份**：`cp data/gsc_orders.db data/logs/db-backups/gsc_orders.db-before-<功能>-<日期>`。
- 备份放 `data/logs/db-backups/`，**不要放根目录**；保留最近 5 份即可。
- 历史散落在根目录的 11 份备份已归档到 `data/logs/db-backups-archive-20261209.zip` 并清理。
- golden 基准快照（`tests/fixtures/golden_snapshot.json`，已 gitignore 不入库）最近一次本地刷新在 12-10 00:42（`2318ed2`，185 磅单 / 200 订单），之后业务数据继续增长，跑 `test_golden.py` 可能报「字段被改写」，多为结算回填与源端修正；逐条确认数据正确后再 `--update`，不要盲目刷新。

---

## 8. 已知未决事项

- `GROUPS["已完成"]` 仍含作废单（5/6），导出口径值得复核。
- 线上被供应商取消的未取号单会持续累积 `deleted` 记录（已隐藏，不影响展示与导出）。
- 面板进程若从 agent 后台启动仍可能被回收；长期驻留请用户自己双击 exe 或开「开机自启」。
- 无 CI；golden 基准需人工确认后刷新。
- GSC 晚间偶发 502 / 慢响应；已用直连 + 下载超时 + 失败 GUID 缓存缓解，仍可能与源端稳定性有关。

---

## 9. 相关文档

| 文档 | 内容 |
|---|---|
| `README.md` | 使用说明：快速开始、日常使用、配置、核心机制、测试 |
| `docs/README.md` | 文档索引：docs/ 全部文档的定位、适用对象与阅读路径 |
| `docs/PROJECT_STRUCTURE.md` | 项目文件与内容结构：逐文件职责、分层依赖、路由权限、持久化清单、改动落点 |
| `docs/EXPERIENCE.md` | 开发经验与踩坑记录（最终正确结论 + 可复用经验） |
| `docs/SESSION_ARCHIVE.md` | 会话归档：按日期与时间线保留 7 份每日日志的结论、改动与提交 |
| `docs/DOWNSTREAM_STATEMENT_CHANGES.md` | 下游对账单导出改动的详细说明（版式 / 公式 / 验证 / 已知差异） |
| `docs/_source_evidence.md` | GSC 扣点字段映射的源码级核查证据 |
| `docs/DEPLOY_CHECKLIST.md` | HTTPS 反代部署与头透传验证清单 |
| `docs/PROJECT_HANDOVER.md` | 本文档：换电脑恢复 + 全部会话改动总览 |

> 维护约定：以后有重要改动，除更新 README / CHANGELOG 外，也同步更新本文档的「改动总览」与「关键决策」，保持交接信息不过时。
