# GSC 工作台 · 会话归档（2026-12-06 ~ 2026-12-19）

> **用途**：把 `.workbuddy/memory/` 下 7 份每日会话日志归纳成仓库内可查的归档，按日期与时间线保留每次会话的起因、结论、改动与提交。
> **与其它文档的分工**：本文是**时间线归档**；主题化的「最终正确结论 + 踩坑经验」见 [`EXPERIENCE.md`](EXPERIENCE.md)；换电脑恢复与改动总览见 [`PROJECT_HANDOVER.md`](PROJECT_HANDOVER.md)；使用说明见 [`../README.md`](../README.md)。
> **说明**：原始日志保留在 `.workbuddy/memory/`（本地，不提交 git），本文不复制其中已被推翻的中间结论；已做脱敏（不含真实账号密码、手机号、客户公司名、用户 UUID）。

---

## 索引

| 日期 | 主题 | 代表性成果 | 主要提交 |
| --- | --- | --- | --- |
| 12-06 | 起步：接口逆向与工作台雏形 | 纯 HTTP SSO、加密协议、磅单/照片/驾驶证接口、统一工作台 8788 | 初始提交 |
| 12-07 | 功能成型：导出、定时任务、口径纠错 | 对账单/结算单导出、cron 调度、扣点「率/值」辨析、代码分层 | `cd0a6ac` |
| 12-08 | 同步机制升级与回归体系 | 幂等 UPSERT、单写锁、统一同步五段式、golden 夹具、响应式 | `ffa636a` `64cd950` `f499135` 等 |
| 12-09 | 数据严谨性与工程化 | 删除单/作废单隐藏、exe 面板、仓库改名与 Release、用户 ID 自动获取 | `49bd2fb` `7ce8799` `c73d9c0` `38b50ae` |
| 12-10 | 登录门禁与工作台产品化 | 独立账号/角色权限、供应商配置、导出弹窗、移动端、卡片交互 | `4f96217` `13c84ad` |
| 12-12 | 对齐官方与安全加固（v1.2.0） | 字段与扣点口径对齐、导出必填与内联错误、RSA 加密、多端会话 | `07656b6` `3a835c2` `3b2616e` |
| 12-19 | 运行环境自愈 | WorkBuddy 内置 Python 被重置 → 依赖迁系统 Python、`start.bat` 探测 | 工作区改动 |

---

## 2026-12-06｜起步：接口逆向与工作台雏形

**主线**：从浏览器调试转向「纯 HTTP 抓取 + 本地 SQLite + 网页展示」，搭出项目原始骨架。

- **登录两条路**：密码登录（`sign-in?sp=...`）与「其他登录」= 浪潮 InspurId OAuth2/CAS SSO；最终采用纯接口 SSO，链路为 `routerRedirect → oauth2/authorize → CAS /login(execution) → POST → callback?ticket → authorize?code → #/ssologin`，完全脱离浏览器与 CDP 代理。
  - 跨两域跳转必须用 `urlparse(hostname)` 选 session，不能子串匹配；CAS 表单无 action 需 POST 到当前完整 URL；每次重登用全新 CAS session（避免浪潮 TGC 残留跳过表单页）。
  - 会话 Cookie 名 `caf_web_session`；文件 `gsc_core/http_sso.py`（当时仍叫 `gsc_login`）。
- **加密协议逆向**：`getListPage` 请求体 AES-128-CBC（随机 key + 固定 iv）+ RSA 公钥加密 key，请求头 `Idp-Content` / `Idp-Header` / `FContext`；磅单 `getCardData` 为明文 JSON，参数名是 `id` 不是 `dataId`。
- **数据模型**：`orders`（预约单）+ `track_pound`（磅单）；状态 `PREORDERSTATUS` 1=未取号 2=已取号 3=已入场 4=已完成（进行中 = 1/2/3/7，已完成 = 4/5/6）；照片存 `images/{订单号}/`。
- **照片接口突破**：`POST /api/BP/EIS/v1.0/task/getFiles`，`billID` 传**质检 ID** 取质检/过磅照片、传**订单 ID** 取驾驶证照片；下载用返回的 `ID`（GUID），用 `FilePath` 会 500。质检 ID 由明文接口 `registerdata/runtime/query`（`configid=zmpykt_getInspectionIdByOrder`）查得。
- **工作台雏形**：统一入口 `web/app.py`（8788）+ `index.html` 左侧导航 + 三个 iframe 面板（木片预约 / 定时任务 / 接口测试）；分页瀑布流、筛选 chips 按 tab 动态渲染、详情页驾驶证灯箱。
- **定时任务**：`refresh_loop` → 定时任务面板（启停/立即执行/日志落库分页）→ cron 表达式调度（自写轻量解析器，`0 8-23 * * *`）；已完成磅单改为翻页增量、无新增早停。
- **经验**：刷新登录状态的三处坑（`routerRedirect` 302 视为已登录、强制重登清 Cookie、CAS 表单 execution）；探测与用户信息分离 + 缓存 + 「被踢下线」识别；`GBK/UTF-8` 日志与请求环境坑后续才暴露。

## 2026-12-07｜功能成型：导出、定时任务、口径纠错

- **Excel 导出两种格式**（复刻客户模板）：按钮「导出 Excel」→ 木片对账单；按钮「导出对账单」→ 木片结算单（命名错位是已知陷阱）。结算单含税单价 = GSC 结算价 + `SETTLE_PRICE_ADJUST`（-5），含税总价 = 结算重量 × 含税单价。
  - 金额一律 `Decimal` + `ROUND_HALF_UP`：float `round()` 在 .5 尾数上会少算 1 分（138 行里 39 行受影响）。
- **字段口径大纠错**：
  - 推翻「非合约木片恒 0 / 大扣点恒 0」等早期结论；最终确认 GSC 有「率」（LARGEAREA/BARK 等，仅质检参考）与「值」（UDEC 系列，结算口径）两套字段，只有「值」进结算。
  - 统一到 `gsc_core/deduct.py` 单一来源（抓取/网站/导出共用）；`UDEC1/UDEC2` 是「量」不是扣点；司磅重量 = `NETWEIGHT`（不是 `SOURCEID_NETWEIGHT` 结算净重）。
- **源码级核查**：登录 GSC 下载前端 JS，挖到 `MobileForm/getAll?styleId=...`（磅单表单设计元数据），`ControlConfig[].label` 是字段中文名的唯一权威来源——此前凭猜测的映射多处错误由此纠正。
- **定时任务状态持久化**：`task_state` 表存 cron/开关，重启自动恢复；`--no-restore-tasks` 可干净启动。
- **工程化**：
  - 代码瘦身 4291→2941 行：`web/app.py` 只做路由，拆出 `orders_service.py` / `scheduler_service.py` / `session_service.py`；`http_utils.BaseHandler` 统一响应。
  - 环境坑修复：`start.bat` 中文乱码（改纯 ASCII + CRLF）；WorkBuddy 终端注入 `HTTP_PROXY` 使请求走代理变慢/502（`_new_session()` 默认 `trust_env=False`）；`ThreadingHTTPServer` + `allow_reuse_address=False` 防双进程；照片下载单张总时长上限 300s、失败 GUID 缓存不重试。
  - 搜索支持流水号（`EXISTS track_pound.sno LIKE`）；前端 `load()` 用 `pendingReset` 避免快速输入丢请求；卡片改 CSS Grid 横向排序。
- 首次推送 GitHub（`cd0a6ac`）；初始凭据/客户名凭据不进库，`.env.example` 提供模板。

## 2026-12-08｜同步机制升级与回归体系

- **页面统一**：抽出 `web/common.css` 设计变量与组件；四个面板视觉统一、iframe 内隐藏自带通栏；品牌统一为「GSC 平台」。
- **修「已完成磅单当日结算数据不更新」**：过磅当刻抓到的是待质检空壳，旧逻辑因已有磅单不再重抓 → 新增未结算重抓（`unsettled_pound_orders` + `run_fetch_completed` 兜底步）。
- **双任务合并为「统一同步」**（先出 PRD 再实施）：
  - 数据层 `migrate_sync.py`（`sync_lease` / `sync_receipt` / `sync_skip_log` / `order_status_event` 等表 + 列），写入口改幂等 UPSERT。
  - 回归夹具 `tests/` 先建立（golden 语义：只增不减、不被改写；空值回填/新增放行）。
  - 实施中实测修复：SQLite 部分索引无法命中 OR 表达式 → 改生成列 `is_unsettled`；`photo_count` 取 `MAX(旧值,新值)` 防清空；`settled_at` 首次插入也计算；`save_pound` 补 `finally` 防连接泄漏。
  - 写边界 `POUND_WRITE_SCOPE`（new/manual/transition 全列；unsettled 只写结算列；backfill 不写）；`resync_pound` 抽出。
  - 单写锁 `sync_lease`：`BEGIN IMMEDIATE` + TTL 30 分钟 + owner 校验 + 心跳续租；被锁时写 skip 留痕。
  - `run_unified_sync` 五段式：拉进行中全量 → 比对 new/changed/removed 并记状态事件 → 分派抓取（removed 走 transition）→ 已完成分批翻页早停（每批 2 页→后改 3 页、连续 3 批无变化才停）→ 未结算兜底重抓 + 写回执。旧 `orders` / `completed` 变为 deprecated 别名。
  - 面板回执条 + 拦截横幅（去重、失败标红、关面板停轮询）；`test_idempotent` 逼出真 bug：unsettled 兜底抓到的 0 会覆盖真实扣点 → `POUND_ZERO_AS_ABSENT_SCOPES={unsettled}` 把「0 且旧值>0」判为源端未结算、保留旧值。
  - 功能测试发现并修：removed 分支从不改 `group_name`，导致每轮重复判「移出」→ `move_order_group` 显式归入「已完成」。
  - 作废单（状态 5/6 或带 `CANCELTIME`）退出未结算重抓队列，避免永远重抓。
- **日期筛选三次迭代**：范围日历（点两下）→ 回退单日期按钮 → 最终定稿「📅 图标 + 弹窗内选区间」（`f499135`）。教训：业务方不认「点两下才生效」的区间控件。
- **前端源码判定作废口径**：登录抓 SPA 与列表设计元数据，确认 `PREORDERSTATUS` 5=预约作废、6=过号作废、7=已叫号；编号尾 015 的单不是作废单，而是「未取号单被线上物理删除」。
- **响应式与布局**：定时任务页三档断点；单卡与统计条统一 1040px 内容列；订单列表 1/2/3 列。
- 测试：新增 `test_idempotent` / `test_unified_sync` / `test_skip_classify` / `test_write_scope` / `test_sync_lock` 等，8 套 172+ 项全过。

## 2026-12-09｜数据严谨性与工程化

- **已删除订单隐藏**（`49bd2fb`）：`orders.deleted` 列；同步时按 `BILLCODE` 回查，线上查不到则打标隐藏、再出现自动恢复。
- **作废单隐藏**（`7ce8799`）：`orders.voided` 列，`save_orders` 按状态 5/6 设置，列表/统计/导出统一过滤；本地记录保留可追溯。
- **Windows 可视化面板**：`launcher.py`（tkinter 自绘 + ctypes 托盘，启停/重启/打开 Web/开机自启/单实例/接管已有服务）；随后 PyInstaller 打包 `GSC工作台.exe` + Q 版透明 PNG 生成 9 档图标（`3fa1b3d` → `36ab3b3`）。
- **目录与工程整理**：移除 `启动面板.bat` 只留 exe；根目录整理（脚本入 `scripts/`、文档入 `docs/`）；清理根目录 11 个开发期 DB 备份并归档；`.gitattributes` 统一换行（`.py/.sh/.md/requirements` LF、`.bat` CRLF、二进制）；`requirements.txt` 补漏掉的 `pycryptodome`。
- **仓库运营**：重写 README；GitHub 改 About/topics；发布 Release `v1.0.1`（完整可运行包 `GSC-Workbench-v1.0.1-full.zip`，后补入最新代码重打）；仓库改名 `gsc-login` → `gsc-workbench`（旧地址自动跳转）。
- **用户 ID 自动获取**（`c73d9c0`）：新增 `gsc_core/identity.py`，登录后从 `userinfos/data` 取 `userInfo.id` 注入抓取/加密两侧；`.env` 不再需要 `GSC_CREATOR_ID`。
- **其他**：新增 `docs/PROJECT_HANDOVER.md`（交接恢复指南）；修复「待补抓横幅」虚报（`covered` 只标本轮真抓到磅单的单，`skip_summary` 增加 final/exclude_hidden/distinct 过滤，`fc6e883`）；排查 GSC 晚间偶发 502（代理 + 源站慢双因素）。
- 测试盘点：8 个纯逻辑脚本 + 3 个 golden 相关脚本，纯逻辑合计 200+ 项断言；golden 快照滞后时「改写」多为回填/源端修正，需人工确认后才 `--update`。

## 2026-12-10｜登录门禁与工作台产品化

**主线**：工作台从「内部工具」长成有账号、权限、配置与移动端体验的产品。

- **目录改名** `gsc_login` → `gsc_core`（`3db6182`），24 文件 71 处引用纯替换。
- **客户名脱敏**：去掉硬编码甲方/乙方名，改为 `gsc_session` 表缓存 + `/api/status` / 会话接口动态获取公司全称；前端占位 + JS 回填。
- **工作台独立登录门禁**：
  - `web/auth_service.py`（PBKDF2 哈希 + `logs/auth.json`；`logs/sessions.json` 会话；记住我 30 天滑动续期；IP 绑定）；`login.html` 响应式登录页；`app.py` `_require_auth` 统一拦截（页面 302、接口 401）。
  - 角色权限 `admin` / `user`：普通用户仅「木片预约」；`_check_permission` + 页面/接口白名单；新增用户管理页。
  - 头像/昵称 + 右侧个人抽屉（改昵称、改密码、退出）；登录页移除改密入口（改密必须已登录）。
  - 修「未登录访问 `/login` 无限重定向」：`_check_permission` 先放行公开路径（教训：冒烟不能只 grep，必须校验 `/login` 返回 200）。
- **上游供应商配置**：`suppliers` / `supply_type_config` 表；配置页管理公司名、供货类型（先款后货/先货后款）、单价减价（支持自定义任意金额）、图标字、合同编号；导出弹窗选供应商决定乙方名与减价。
- **导出体验**：导出弹窗（选供应商/期数/合同编号）；修复弹窗不居中（全局 `*{margin:0}` 覆盖原生 `<dialog>` 的 `margin:auto`，需显式写回）；普通用户看不到供应商的 403 → 新增只读 `/api/export/suppliers`；导出锁定「已完成」数据，进行中隐藏导出按钮。
- **日期筛选类别**：新增「录单 / 磅单」切换（`date_type=create|pound`），筛选下推到 SQL；新增 `tests/test_date_filter.py`（18 项）。
- **卡片与交互**：点击分流改 `#list` 事件委托（磅单区 → 供货跟踪，其它 → 详情）；磅单区块只在已完成卡片展示；数值区固定两行、标签块只包文字、留白对齐；分页改 21 条/页。
- **移动端**：`index.html` 导航改底部标签栏（普通用户单 tab 自动隐藏）；用户管理页与供应商配置页表格→卡片重做；配色规范（管理员灰、普通用户蓝；供应商按供货类型分色）。
- **其他**：管理员角色固定不可降级；用户「重置密码」改「编辑」弹窗（密码 + 角色同事务）；`scripts/reset_admin_password.py` 管理员忘记密码救急；用户 Cookie 落盘 `session_cookie.json` 解决重启后会话失效；`_send_index` 服务端渲染公司名兜底（同时排查中误删过 `auth.json`/`sessions.json`，会话失效需重登，已重建）；登录页去默认口令提示、副标题定稿「登录后可查看木片预约情况」。
- 收尾：提交 `4f96217`（21 文件 +3380/-326）；README 更新 `13c84ad`；Release `v1.1.0`（完整包 `dist/GSC-Workbench-v1.1.0-full.zip`，不入库）。

## 2026-12-12｜对齐官方与安全加固（v1.2.0）

**主线**：一边把页面字段/扣点/导出逐项对齐 GSC 官网与官方对账单，一边完成登录安全加固与导出体验收尾。

- **已完成总数 187→188**：口径改为严格对齐线上 Total——`query_orders`/`db_stats` 只过滤 `deleted=0`，作废单（状态 5/6）计入展示、统计与导出；`voided` 标记仍保留供抓取/队列层排除。
- **定时任务「全量执行」**：`run_unified_sync(full=True)`（已完成固定翻满前 10 页、逐页推进不早停）；`TaskRunner.run_full_once_now()`；`/api/tasks/run_full`；面板按钮按 `full_supported` 条件渲染。
- **页面字段 1:1 对齐官方**：
  - 抓 `MobileForm/getAll`（预约单/磅单）拿到 5 段 JSONP，以 `ControlConfig.label` + `LayoutConfig.childs` + `express.hide` 为权威；纠正此前写反的多处 label（如磅单「供应商/结算品类/非合约木片扣点」、预约单「往来单位/厂名/到货日期/预约类型/预约产品/车辆牌照/货主」）。
  - 补齐缺失字段（合格比例%、净重（结算）、发霉发黑片 UDEC34、竹类 6 个扣点、是否含票、货主等）；`MAPPING_VERSION` 升到 4。
  - 扣点区块按产品类型/状态互斥显示（木片类 ⇔ 非竹类且 STATUS=9；竹类 ⇔ 竹类且 STATUS=9）；`NETWEIGHT`/`SOURCEID_NETWEIGHT`/`UDEC3`/`UDEC4` 等逐字段复现官方 `hide`；空值显示空白（去掉「—」占位，列表卡片占位保留）。
- **对账单口径定稿并全量补数**：用官方两份对账单逐列比对，确认「非合约木片」= `UDEC2`（非 `UDEC20`）、其余 6 列为 `UDEC11/12/14/16/17/18`、筛选必须 `date_type="pound"`；新增 `statement_deduct_values()`；全量重抓 212 笔磅单补齐字段；两份官方对账单 4 个 sheet 行数/重量/金额一致。
- **文档归纳**：新增 `docs/EXPERIENCE.md`；`PROJECT_HANDOVER.md` 更新并脱敏；`_source_evidence.md` 替换为最终定稿口径；删除 `CHANGELOG-2026-12-09-identity.md`；删除两条已作废的记忆条目；提交 `07656b6`。
- **数据清理**：清理 525 张早期 GUID 命名的冗余照片（仅删「同目录已有对应 FileName 正确文件」的重复副本，移至备份目录）；修复状态 5/6/7 映射（预约作废/过号作废/已叫号）。
- **登录安全加固**：
  - 两级防暴力破解锁定（IP+账号 5 次 / IP 跨账号 20 次，锁 15 分钟，持久化）；敏感写接口限流；移除 CORS `*`。
  - 登录密码 RSA-OAEP/SHA-256 加密传输（`/api/auth/pubkey` + 私钥缓存 `logs/auth_rsa.pem`）。
  - 会话 Cookie 落盘改跨平台 AES-256-GCM（`dpapi.py` 内部重写，密钥 `.gsc_cookie_key`，旧明文自动迁移）——放弃了仅 Windows 可用的 DPAPI。
  - Cookie `Secure` 随 `X-Forwarded-Proto` 动态开启；新增 `/api/diag/headers` 与 `docs/DEPLOY_CHECKLIST.md`（1Panel 反代 TLS 方案）。
- **会话管理**：在线/有效登录会话合并列表；按会话「踢出」；自动刷新；手机端会话列表溢出修复；同一账号最多 3 台并发（第 4 台挤掉最早登录的，被挤设备提示 `reason=evicted`）；修复「同账号其他设备踢不掉」（按 `sid` 判断当前会话而非用户名）；会话头像取昵称首字。
- **导出与交互收尾**：
  - 结算单表头日期跟随筛选范围；导出弹窗加磅单日期筛选并改为同款自定义日历（未来日期禁用、必填、字段级内联错误提示替代被 `<dialog>` 遮罩压住的 toast）；无数据时返回提示不下发空 Excel；修复空数据倒序 SUM 公式导致 WPS 报警（`_write_sum` 空区间写 0）。
  - 切回「木片预约」`postMessage` 自动刷新（silent 模式防闪烁）；iframe 隐藏时广播可见性停轮询；导出弹窗按类型区分标题/说明；`alert` 改轻量 toast。
  - 布局根治：详情页头部改对称三栏 grid，用户胶囊从 fixed 浮层移入侧边栏（带角色副标题），移动端保留顶部头像。
- **代码审查修复**：`query_orders` 的 LIKE 通配符转义（`%/_/\`）；`status`/`product_type` 过滤从 Python 层下推 SQL。
- 提交 `3a835c2`（v1.2.0）与 `3b2616e`（内联错误）；新增 `tests/test_auth_sessions.py`（多端/按会话踢出，9 项）。

## 2026-12-19｜运行环境自愈

- **现象**：「接口测试」重登报 `Could not find a suitable TLS CA certificate bundle, invalid path: ...certifi\cacert.pem`。
- **根因**：WorkBuddy 内置 Python 3.13.12 当日被重装/刷新，`Lib/site-packages` 被清空（只剩 pip）；旧服务进程仍内存运行，但 `certifi` 的 `cacert.pem` 已不存在，所有 HTTPS 在证书校验阶段失败。
- **处理**：
  - 改用系统 `C:\Python\Python314`（已有 requests / certifi / pycryptodome），补装 `openpyxl`。
  - `start.bat` 与 `launcher.py` 同策略：按 `GSC_PYTHON` → WorkBuddy 3.13.12 → PATH python → Python314 顺序，用 `import requests, openpyxl` 校验后挑选可用解释器。
  - 重启 8788，自动恢复统一同步定时任务（`0 8-23 * * *`）；验证 websession 有效、`/login` 200。
- **经验**：工具托管目录里的 Python 会被更新重置，项目依赖应装在系统 Python / 项目 venv。

---

## 会话之外的当前状态（截至 2026-12-24）

- 最新提交：`3b2616e fix(导出): 磅单日期必填提示改为字段级内联错误`。
- 工作区有**尚未提交**的后续改动（多端会话上限/按会话踢出、会话头像昵称、12-19 环境修复等）：
  - 修改：`README.md`、`docs/EXPERIENCE.md`、`start.bat`、`web/app.py`、`web/auth_service.py`、`web/index.html`、`web/login.html`、`web/orders_page.html`、`web/scheduler_page.html`、`web/test_page.html`、`web/users_page.html`
  - 新增：`tests/test_auth_sessions.py`
- 待办/风险：golden 基准为 12-10 快照，跑出「改写」需人工甄别后 `--update`；无 CI，测试需手动跑 12 个脚本；GSC 源站晚间偶发慢/502。

---

## 相关文档

| 文档 | 内容 |
| --- | --- |
| [`EXPERIENCE.md`](EXPERIENCE.md) | 按主题归类的最终结论与可复用踩坑经验 |
| [`PROJECT_HANDOVER.md`](PROJECT_HANDOVER.md) | 换电脑恢复步骤、改动总览、关键决策、测试体系 |
| [`DEPLOY_CHECKLIST.md`](DEPLOY_CHECKLIST.md) | 1Panel/Nginx HTTPS 反代部署与头透传验证 |
| [`_source_evidence.md`](_source_evidence.md) | 字段与接口取值的源码级核查记录 |
| [`../README.md`](../README.md) | 使用说明（启动、界面、配置、核心机制、版本历史） |
