# GSC 工作台 · 开发经验与踩坑记录

> 本文档从 `.workbuddy/memory/` 多日工作日志中提炼，只保留**最终正确结论**与**可复用的踩坑经验**，不含已被推翻的中间结论。按主题归类，供后续开发、维护、换人接手时查阅。

---

## 1. 登录与接口逆向

- **纯 HTTP SSO 登录**（`gsc_core/http_sso.py`）：走浪潮 InspurId CAS SSO，链路为 `routerRedirect(401+授权URL) → oauth2/authorize → CAS /login(拿 execution) → POST login → callback?ticket → authorize?code → GSC #/ssologin`。
- **跳转链跨两域**：选 session 必须用 `urlparse(hostname)` 判断，不能用子串匹配（query 里 `redirect_uri` 含另一域名会误判）。
- **CAS form 无 action 属性**：需 POST 到当前页完整 URL（含 service 参数）。
- **每次重登用全新 CAS session**：单例 session 会残留浪潮 TGC（ticket-granting cookie），第二次登录时浪潮记住已登录、跳过 CAS 表单页导致找不到 `execution`。
- **会话失效判定**：`/api/runtime/sys/v1.0/websession` 返回 401/403 即失效；302 表示已有会话（复用），不是错误。
- **用户 ID 自动获取**：登录后 `GET {GSC_BASE}/api/runtime/sys/v1.0/userinfos/data` 取 `userInfo.id`（= `userInfo.userId`），写入本地库 `gsc_session.creator_id`；进程重启后 `identity.get_creator_id()` 从库回填。`.env` 不配置用户 ID。**易混淆值**：`websession` 的 `sessionId`=用户编码（code），Cookie 解码 UUID 是会话 ID，都不是 CREATOR_ID。
- **会话 Cookie 落盘**：GSC 登录 Cookie 只存内存，重启即失效。`http_sso.py` 用 `_load_cookies/_save_cookies` 把 Cookie 存到 `data/session_cookie.json`（含 domain/path），重启后自动静默复用；该文件现已 AES-256-GCM 加密（见 §11）。
- **公司名取 `user.name`**：`userinfos/data` 的 `userInfo.name` 才是公司全称，`orgName` 是角色名（如「竹木片供应商」），顶部栏与导出甲方名都勿取错。
- **工作台登录门禁**（`web/auth_service.py`，独立于 GSC 账号）：
  - 账号存 `data/logs/auth.json`（PBKDF2-HMAC-SHA256 加盐哈希 + `role` + `nickname`），会话存 `data/logs/sessions.json`；改密码/角色同锁内完成，管理员角色固定不可降级。
  - 同账号最多 3 台并发（`MAX_SESSIONS_PER_USER`），第 4 台登录挤掉 `created` 最早的一台并向其返回 `reason=evicted`；过期/IP 变化/被踢的会话要**删除**而非保留，否则白占并发名额。
  - 对外用会话标识 `sid`（token sha256 前 10 位）区分同一账号的多台设备；踢出按 `sid` 判断「当前会话」，不要按用户名判断（否则同账号其他设备永远踢不掉）。
  - `_check_permission` 必须先放行公开路径（`/login`、`/common.css`、`/api/auth/*` 等），否则未登录访问登录页会被 302 回 `/orders` 形成死循环。冒烟测试必须校验 `/login` 返回 200 与页面标题，不能只 grep 某元素计数。
  - 普通用户接口白名单在 `app.py` 的 `_USER_API_PREFIXES`；新增普通用户要用的只读接口（如 `/api/export/suppliers`）必须落入白名单前缀，否则 403 会被前端当空数据。

## 2. 接口加密协议

- `getListPage` 请求体加密：**AES-128-CBC**（随机 key + 固定 iv `fastdwebfastdweb`）+ RSA 公钥加密 key；请求头带 `Idp-Content` / `Idp-Header` / `FContext`（usertoken + functionid + datatoken）。
- **磅单 `getCardData` body 是明文 JSON**（`{styleId, id}`），不加密；参数名是 `id` 不是 `dataId`。
- 质检 ID 查询：明文接口 `registerdata/runtime/query`，`configid=zmpykt_getInspectionIdByOrder`。
- 照片列表：`POST /api/BP/EIS/v1.0/task/getFiles`，`body={"billID": <质检ID或订单ID>, "tag": ""}`。**billID=质检ID** 取磅单照片，**billID=订单ID** 取驾驶证照片。下载用返回的 `ID`（GUID）而非 `FilePath`（FilePath 会 500）。

## 3. 字段映射与扣点口径（核心，反复踩坑）

### 3.1 权威来源

- **字段中文 label 的唯一权威来源** = GSC 表单元数据 `MobileForm/getAll?styleId=...` 的 `ControlConfig[].label` 与 `LayoutConfig.childs`（展示顺序）+ `express.hide`（显隐条件）。
- **不是** `qryInfo.Cols[].Name`（那是数据库列名，不是官方中文 label）——曾误读导致 label 全部改反。
- 磅单 `styleId=6db5f9d8-...`，预约单 `styleId=af530589-...`。响应是 **5 段 JSONP**（qryInfo/mobileForm/mobileLang/wfInfo/cardInfo），需用 `raw_decode` 逐段解析。

### 3.2 两套扣点字段

GSC 磅单有「率」与「值」两套扣点字段，**只有「值」（UDEC 系列）进结算**：

- **「率」字段**（仅质检参考，绝不进结算）：`LARGEAREA`（过大片）、`BARK`（树皮）、`INEPTMATERIAL`（腐材）、`BAMBOOCHIPS`（杂木片）、`BAMBOOJOINT`（竹节）、`SHAVINGS`（竹屑）、`BITSOFWOOD`（木屑）、`SUNDRIES`（杂物）。
- **「值」字段**（UDEC 系列，结算口径）。

### 3.3 扣点「值」字段映射（最终正确结论）

| 扣点项 | 字段 | 说明 |
|---|---|---|
| 过大片扣点 | UDEC11 | 杂木/竹类另有 UDEC22 |
| 木屑/碎末扣点 | UDEC12 | 二段 UDEC13 |
| 树皮/树枝扣点 | UDEC14 | 二段 UDEC15 |
| 木节扣点 | UDEC16 | |
| 腐材扣点 | UDEC17 | |
| 杂物扣点 | UDEC18 | |
| 杂物个数扣点 | UDEC19 | |
| 非合约木片扣点 | UDEC20 | |
| 超大片扣点 | UDEC21 | |
| 竹类扣点 | UDEC27/26/22/25/23/21 | 仅竹类显示 |

**「量」字段（不是扣点）**：UDEC1（杂物个数）、UDEC2（非针叶木木片量）。

### 3.4 对账单扣点口径（与质检扣点不同！）

这是最容易踩的坑，已用官方对账单逐列比对钉死：

- **对账单「非合约木片」列 = UDEC2（非针叶木木片量）**，不是 UDEC20（非合约木片扣点）。
- 其余 6 个对账单扣点列（过大片/木屑/树皮/木节/腐材/杂物）= UDEC11/12/14/16/17/18，与质检扣点一致。
- 因此**质检扣点口径**（`quality_deduct_values()`，页面展示）与**对账单扣点口径**（`statement_deduct_values()`，导出）必须分开：前者「非合约木片扣点」取 UDEC20，后者「非合约木片」取 UDEC2。

### 3.5 其他关键字段

- 司磅重量 = 净重 = 毛重 − 皮重 = `NETWEIGHT` 裸字段（**不是** `SOURCEID_GROSSWEIGHT` 毛重，**不是** `SOURCEID_NETWEIGHT` 结算净重）。
- 结算重量 = `UDEC3`，结算金额 = `UDEC4`，结算价格 = `SETTLEMENTPRICE`。
- 总扣点 = `TOTALDEDUCTIONPOINTS`，水分 = `MOISTURE`，合格比例 = `QUALIFIEDPROPORTION`。
- **结算重量 = 司磅重量 ×（1 − 总扣点/100）**，56/56 验证。

### 3.6 显隐条件（hide）

- 扣点两组互斥：木片类扣点显示 ⇔ 非竹类 且 `STATUS=="9"`（已确认）；竹类扣点显示 ⇔ 竹类 且 `STATUS=="9"`。
- `NETWEIGHT`（净重·司磅）在 `CALCULATESTATUS=="9"` 时隐藏；`SOURCEID_NETWEIGHT`（净重·结算）在质检未完成时隐藏（该字段接口恒 None，实际恒隐藏）。
- `UDEC3/UDEC4/TOTALDEDUCTIONPOINTS/MOISTURE` 仅 `STATUS=="9"` 显示；`SETTLEMENTPRICE/QUALIFIEDPROPORTION` 无 hide，恒显示。

## 4. 预约单字段映射

| 字段 | 官方 label | 备注 |
|---|---|---|
| VENDOR_NAME | 往来单位 | 不是「供应商」 |
| ORGANIZATION_NAME | 厂名 | |
| BILLDATE | 到货日期 | |
| BILLTYPE_NAME | 预约类型 | |
| PRODUCTTYPE_NAME | 预约产品 | |
| CARNUM | 车辆牌照 | |
| REMARK | 货主 | 不是 CREATOR |
| UTEXT1 | 是否含票 | 0 否 / 1 是 |
| PACKNUM / UDEC1 / UTEXT3 | 包数/排数/包型装车方式 | 仅「废纸预约」显示 |

- `CREATOR`（创建人）官方不在展示列表。
- 状态映射 `PREORDERSTATUS`：null/1=未取号、2=已取号、3=已入场、4=已完成、5=预约作废、6=过号作废、7=已叫号。
- 作废判据：PREORDERSTATUS ∈ {5, 6}；5 还带 CANCELTIME/CANCELREASON/CANCELUSER。

## 5. 空值显示

- 官方对空值**直接显示空白**，不做「—」破折号占位。前端 `field()` 把 `null/undefined/''` 统一转空字符串即可。
- 列表卡片上的单号/车牌「—」占位是卡片场景可读性设计，可保留。

## 6. 导出 Excel

- **命名陷阱**：页面按钮「导出下游对账单」产出的是「木片对账单」（列名「销售含税单价/总价」）；按钮「导出上游对账单」产出的是「木片结算单」（列名「含税单价/总价」）。
- 对账单列顺序 = 官方模板 + 最左序号列（21 列）。
- **下游对账单附加表**（对照 `2…对账单.xlsx`）：`对账单` 汇总松木→杂木→桉木（A2 用 `VSTACK/HSTACK/SEQUENCE` 动态数组公式从品类表生成表头 + 明细 + 合计行，合计紧跟明细、B 列「合计」；公式文本须保留 `_xlfn.` 前缀，openpyxl 用 `ArrayFormula(ref, text)` 写并置 `fullCalcOnLoad`，除 A2 外其余区域清空只留样式（用户要求，不写缓存值）；必须补 `cm="1"` + `xl/metadata.xml`（openpyxl 不支持，保存后改 zip/XML 注入），否则动态数组会被当作旧式 CSE 数组公式、每个格子都显示公式；A2 可缓存 v="序号"）；`松木`/`杂木`/`桉木` 品类表 = 去掉序号列的主表 + 备用空行 + 合计（E/H/J）+ 签名区，销售含税总价 J 列写公式 `=H*I`（未结算行留空）；`松 mm.dd`/`杂 mm.dd`/`桉 mm.dd` 送货单 E7=`E9`、E9=`B{发货日期行}`，明细不足 5 行补空行（合计 = max(11+n,16)）。品类按品名关键字判断，导出数据里没有的品类就不建表（只存在一种就只加一种）；模板里 `松 12.13` 右侧 J32:Q32 的跨表合计只是手工草稿，不进程序。
- **日期筛选用 `date_type="pound"`（磅单日期）** 才与官方对账单一致，默认 `create`（录单日期）会多/漏行。
- 结算单价格口径：含税单价 = GSC 结算价 − 减价（可配置，默认 5 元）；含税总价 J 列写公式 `=ROUND(H*I,2)`（未结算行留空）；A 列序号写 `=ROW()-4`；B 列交易时间与 L3 结算日期均为真日期值 + `yyyy/MM/dd` 格式（文本格式 `@` 下数字格式不生效，必须写日期值）；A、E–Q、S–T 列为「常规」格式（含表头/合计行），R 列宽 16 字符。
- 结算单导出文件名：`（供方简称-{GSC_SETTLE_BUYER_SHORT}-{GSC_SETTLE_MILL_SHORT}）yyyy.mm.dd - yyyy.mm.dd 木片结算单.xlsx`（单日只写一个日期；未配置时默认占位为 需方 / 纸厂，真实简称在 `.env` 配置）；供方简称取 suppliers.short_name（供应商配置页「简称」字段，旧库自动补列），未填回退公司全称。
- 普通对账单导出文件名：`{需方公司全称}yyyy.mm.dd-yyyy.mm.dd对账单.xlsx`（如 `示例客户有限公司2026.12.13-2026.12.20对账单.xlsx`，单日只写一个日期，未传日期退回当天）；公司名来自登录后注入的 `COMPANY_NAME`，其余筛选条件不再进文件名。
- **金额计算一律用 `Decimal` + `ROUND_HALF_UP`**，不要用 float `round()`（单价减 5 后尾数 .5 的乘积会少算 1 分，138 行里 39 行受影响）。
- 没有磅单的订单也会导出一行（重量类留空），是既有设计，不是 bug。

## 7. 同步机制

- 统一同步 `run_unified_sync`（五段式）：拉进行中全量 → 比对 new/changed/removed → 分派抓取（removed 走 transition；回查线上后由 `upsert_order` 按新状态归组，线上查不到则 `mark_order_deleted` 打标隐藏）→ 已完成按批翻页早停 → 未结算兜底重抓 + 写回执。
- 单写锁 `sync_lease`（`BEGIN IMMEDIATE` + TTL 30 分钟 + owner 校验 + 心跳续期）。
- 写边界 `POUND_WRITE_SCOPE`：new/manual/transition 全列；unsettled 仅结算列；backfill 空集。
- 幂等 UPSERT：空值/空串不覆盖旧值；`extra_fields` 合并而非覆盖；内容无变化直接 return 0。
- 唯一键 `(order_id, sno)`；`bill_code` 与车牌只作校验/可就地更新。
- **陷阱**：`INSERT OR REPLACE` 遇重复 sno 会删行换行并重置新增列，必须用 UPSERT 而非 REPLACE。
- **陷阱**：unsettled 兜底重抓拿到 0 值时，0 是「有效值」会覆盖已落库真实扣点，造成每轮重抓永远补不回。用 `POUND_ZERO_AS_ABSENT_SCOPES={unsettled}` 把「0 且旧值>0」判为源端未结算、保留旧值。
- 已删除单（deleted）与作废单（voided）：保留本地记录打标隐藏，不删除；作废单不进未结算重抓队列。

## 8. 环境与进程

- **两个 Python 分工**：本机 Python 3.14 有 tkinter 无 openpyxl（跑面板/exe UI）；WorkBuddy 内置 3.13.12 有 requests/openpyxl 无 tkinter（跑服务）。`find_server_python()` 按 `start.bat` 顺序探测。
- **HTTP_PROXY 陷阱**：WorkBuddy 终端注入 `HTTP_PROXY`，从该终端启动的服务所有 GSC 请求走本机代理，照片拖几分钟、偶发 502。`http_sso._new_session()` 默认 `trust_env=False` 直连；需要代理时在 `.env` 用 `GSC_USE_PROXY` 直接填地址（如 `http://127.0.0.1:7890` / `socks5://127.0.0.1:7890`，支持省略 `http://` 前缀）。
- **进程被回收**：从 agent 后台会话启动的服务/面板会随会话结束被回收。长期驻留必须用户自己双击 exe 或勾「开机自启」，不能依赖 agent 后台进程。
- **改 Python 代码后必须重启 8788**（模块启动时加载）；HTML/CSS/JS 静态文件直接读盘，无需重启（加 `?v=` 强制不走缓存）。
- **`.bat` 中文编码**：cmd 按 GBK 逐行读，UTF-8 中文会乱码拆断。bat 用纯 ASCII 英文 + CRLF 最稳。
- **git 换行**：`.gitattributes` 统一 `.py/.sh/.md/requirements/.env.example` 为 LF，`.bat` 为 CRLF，图片/数据库/exe/zip 为 binary。
- **8788 端口占用**：外部自动化会不定期拉起服务，重启前先查端口，避免双进程导致定时任务跑两遍。
- **WorkBuddy 内置 Python 会被重置**：`~/.workbuddy/binaries/python/versions/3.13.12` 更新时会清空 `site-packages`（requests/certifi/openpyxl 全没）。旧进程仍在跑时 HTTPS 会报 `Could not find a suitable TLS CA certificate bundle, invalid path: ...certifi\cacert.pem`。依赖装在系统 Python（如 `C:\Python\Python314`），`start.bat` / `launcher.py` 均用 `import requests, openpyxl` 校验挑解释器，缺依赖的会被跳过。
- **dialog 居中**：全局 `* { margin:0 }` 会破坏原生 `<dialog>` 的 `margin:auto` 居中，任何 dialog 需显式 `margin:auto`。
- **Docker / NAS（fnOS）非 root 权限坑**：`COPY` 会保留构建上下文里的源文件权限，NAS 上以 root 检出 / 复制的仓库可能是 600 / 700，镜像里 `appuser`（1000:1001，对齐 fnOS 的 `admin:x:1000:1001`）读 `web/app.py` 直接 `[Errno 13] Permission denied`——构建期已对代码目录 `chown` + `chmod -R a+rX` 兜底；同时宿主机 `./data`、`./images` 由 root 执行 compose 时属主为 root，容器内 appuser 写不了库，改由入口脚本 `docker-entrypoint.py` 在 root 启动时自动 `chown` 成 1000:1001 再降权 exec（非 root 启动则跳过）。

## 9. 前端交互经验

- **卡片点击分流**：用事件委托（`closest('.pound-block')`）替代行内 onclick + stopPropagation，后者会两个页面互相覆盖。
- **日期范围筛选**：业务方不认「点两下」的区间日历交互，最终采用「单图标按钮 + 弹窗内选范围」。
- **「样式一样」的语义**：指组件形态（如标签块）一致，不是把同组数值染成同一样式；含数值的标签要拆成「标签 + 值」两段渲染。
- **CUA/浏览器点击坐标偏移**：内置浏览器 CUA 点击与页面 hit-test 有 20~30px 纵向偏移，点错位置可能是坐标问题而非代码问题。
- **普通用户 API 白名单**：在 `app.py` 的 `_USER_API_PREFIXES`；新增普通用户要用的数据接口必须落入该前缀，否则 403 被前端当空数据。

## 10. 测试体系

- `tests/` 是独立脚本（非 pytest/unittest），`python tests/xxx.py` 单跑，靠 `check()` + 退出码判定。
- 16 个纯逻辑测试 + golden 基准脚本（`test_golden` / `test_golden_sensitivity` / `golden_utils`）。
- **golden 基准语义**：只增不减、不被改写——记录丢失/字段清空=失败；字段被改写=警告；空值回填/新增=放行。
- 基准会随生产库业务数据漂移（结算回填、源端修正），跑出「改写」警告先逐条甄别，确认正确才 `--update`，不要盲目刷新。
- **无 CI**，改动后需手动执行测试。

## 11. 数据安全约定

- 运行数据分两处存放（均已 gitignore，切勿提交）：`data/` 放 `data/gsc_orders.db`、`data/logs/`（含 `auth.json` / `sessions.json` / `auth_rsa.pem` / `auth_lockout.json`）、`data/session_cookie.json`、`data/.gsc_cookie_key`、`data/gsc_meta.json`；项目根 `images/` 放质检 / 过磅照片（体积大，Docker 单独挂载）；`.env`、`*.xlsx` 亦已 gitignore。旧版本位于项目根的同类数据由 `gsc_core/storage.py` 首次启动自动迁入 `data/`，曾放在 `data/images/` 的照片搬回 `images/`（新位置已有则不覆盖；搬不动回退旧路径）。
- 客户公司名、手机号、车牌、单号、合同号、平台域名等敏感信息不写入源码 / 测试 / docs / README；运行时真实值统一放 `.env`（`GSC_BASE_URL`、`GSC_SETTLE_BUYER_SHORT`、`GSC_SETTLE_MILL_SHORT`、`GSC_DELIVERY_BUYER`、`GSC_DELIVERY_ADDR`），代码内只保留通用占位与示例数据。
- `tests/fixtures/golden_snapshot.json` 含真实磅单数据（车牌 / 单号 / 金额），已移出仓库并加入 `.gitignore`，本地用 `python tests/test_golden.py --update` 生成。
- 改表结构/批量改数据前先备份到 `data/logs/db-backups/`（勿放根目录），保留 5 份。
