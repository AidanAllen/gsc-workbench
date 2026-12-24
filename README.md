# GSC 工作台

[![Release](https://img.shields.io/github/v/release/AidanAllen/gsc-workbench?label=release)](https://github.com/AidanAllen/gsc-workbench/releases)
[![Python](https://img.shields.io/badge/python-3.8%2B-blue.svg)](https://www.python.org/)
[![GitHub Repo](https://img.shields.io/badge/GitHub-AidanAllen%2Fgsc--workbench-blue.svg)](https://github.com/AidanAllen/gsc-workbench)
[![GitHub stars](https://img.shields.io/github/stars/AidanAllen/gsc-workbench?style=social)](https://github.com/AidanAllen/gsc-workbench)

从 GSC 平台抓取「木片预约单 / 磅单 / 质检与过磅照片」，落库到本地 SQLite，并提供一个纯本地的网页工作台做展示、定时同步和 Excel 对账结算单导出。**全程纯 HTTP 接口实现，零浏览器 / 零 CDP**，对 GSC 平台只读，不新增、不修改、不删除任何线上数据。

- **可视化面板**：Windows 上一键启停 / 重启 / 打开网页 / 开机自启 / 托盘常驻，双击 `GSC工作台.exe` 即用。
- **统一同步**：一个定时任务搞定「进行中订单刷新 + 已完成磅单增量抓取」，带跨进程单写锁与幂等保护。
- **对账 / 结算单导出**：按当前筛选条件导出，严格复刻线下 Excel 模板与计重、计价口径。

> **当前版本**：`v1.3.0`（2026-12-24） · [GitHub Releases](https://github.com/AidanAllen/gsc-workbench/releases)
>
> 本版新增**完成对账**页面（对账日历 + 已对账日期标记 + 导出日志），重构**下游对账单**导出（品类表 / 每日送货单 / A2 动态数组公式），完善**上游对账单**版式与文件名、多端登录（最多 3 台，可按单条会话踢出）与供应商简称，并完成代码清理与脱敏（运行时敏感配置统一外置到 `.env`）。详见文末[版本历史](#版本历史)。

---

## 目录

- [快速开始](#快速开始)
- [日常使用](#日常使用)
  - [可视化控制面板（推荐）](#可视化控制面板推荐)
  - [网页工作台](#网页工作台)
  - [登录门禁](#登录门禁)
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
- [版本历史](#版本历史)
- [项目文件与内容结构](docs/PROJECT_STRUCTURE.md)（逐文件职责 / 分层依赖 / 路由权限 / 改动落点）
- [项目交接与恢复指南](docs/PROJECT_HANDOVER.md)（换电脑 / 新环境必读）
- [文档索引](docs/README.md)（docs/ 全部文档的定位与入口一览）
- [开发经验与踩坑记录](docs/EXPERIENCE.md)（字段口径 / 环境坑 / 测试约定）
- [会话归档](docs/SESSION_ARCHIVE.md)（2026-12-06 ~ 12-19 每日会话结论与提交时间线）
- [下游对账单改动说明](docs/DOWNSTREAM_STATEMENT_CHANGES.md)（版式结构 / 公式 / 验证 / 已知差异）

---

## 快速开始

### 1. 安装依赖

```bash
pip install -r requirements.txt
```

三个运行时依赖：`requests`（抓取 / 登录）、`openpyxl`（导出 Excel）、`pycryptodome`（`import Crypto`，磅单字段的 AES/RSA 解密，**缺了核心模块无法 import**）。Python 3.8+ 均可。打包 exe 另需 `pyinstaller`，仅构建时用、正常运行不用。

### 2. 配置凭据

复制 `.env.example` 为 `.env`，填写浪潮 GSC 账号密码与平台地址：

```ini
INSPUR_USERNAME=<浪潮账号手机号>
INSPUR_PASSWORD=<浪潮账号密码>
GSC_BASE_URL=<GSC 平台地址，如 http://gsc.example.com:3905>
```

> 以下可选配置不填则使用通用占位，不影响其他功能：`GSC_SETTLE_BUYER_SHORT` / `GSC_SETTLE_MILL_SHORT`（结算单文件名里的需方 / 纸厂简称）、`GSC_DELIVERY_BUYER` / `GSC_DELIVERY_ADDR`（每日送货单收货单位 / 地址）。平台地址与固定业务名称只放 `.env`，源码 / 测试 / 文档不写入真实值。

> **用户 ID 无需配置**：登录后自动从 GSC `userinfos/data` 接口获取（`userInfo.id`，同时用作请求体 `userId` 和 `userToken`），通过 `gsc_core/identity.py` 动态注入抓取与加密两侧，并持久化到本地库 `gsc_session.creator_id`（进程重启后自动从库读取）。`.env` 无需配置用户 ID，换账号会自动更新，不用手改。
>
> `.env` 含明文密码，已在 `.gitignore` 中排除，**切勿提交或外发**。代码只读取 `INSPUR_USERNAME / INSPUR_PASSWORD`（浪潮 InspurId 单点登录），不再保留 `GSC_USERNAME / GSC_PASSWORD`。

### 3. 启动

Windows 日常使用直接双击项目根目录的 **`GSC工作台.exe`**，然后点面板里的「打开 Web」即可。其他方式见下方[日常使用](#日常使用)。浏览器访问 `http://127.0.0.1:8788/`。

> **运行数据统一放在项目根 `data/`**：`data/gsc_orders.db`（数据库）、`data/images/`（照片）、`data/logs/`（日志 / 工作台账号会话 / 数据库备份）、`data/session_cookie.json`（GSC 登录 Cookie，密文）、`data/.gsc_cookie_key`（Cookie 加密密钥）。旧版本散落在项目根的同名数据会在首次启动时自动迁入 `data/`（幂等、不覆盖已有文件），无需手动搬；备份或换机只需带上 `data/` 与 `.env`。

### 4. Docker Compose 部署（Linux / NAS / 服务器）

```bash
cp .env.example .env          # 填写 INSPUR_USERNAME / INSPUR_PASSWORD / GSC_BASE_URL 等
docker compose up -d --build  # 构建镜像并后台启动
docker compose logs -f        # 查看日志（含定时任务输出）
docker compose ps             # 查看容器与健康状态（healthy 即 HTTP 服务就绪）
```

- 访问 `http://127.0.0.1:8788/`；端口默认只绑定宿主机回环，供同机 Nginx / 1Panel 反代（与 [docs/DEPLOY_CHECKLIST.md](docs/DEPLOY_CHECKLIST.md) 一致）。需要局域网直连可在 `.env` 加 `GSC_BIND_ADDR=0.0.0.0`（或临时 `GSC_BIND_ADDR=0.0.0.0 docker compose up -d`），换端口用 `GSC_PORT`。
- **数据持久化**：数据库、照片、日志、工作台账号、GSC 登录 Cookie 统一存于 `data/`（本机为项目根 `data/`，容器内即挂载卷 `/app/data`，目录布局完全一致），重建 / 升级容器不丢数据；备份或迁移只需保留 `data/` 与 `.env`。各路径也可用环境变量 `GSC_DB_PATH` / `GSC_IMAGE_DIR` / `GSC_LOGS_DIR` / `GSC_SESSION_COOKIE_PATH` / `GSC_COOKIE_KEY_PATH` 覆盖，不设置即默认 `data/`。
- 时区固定 `Asia/Shanghai`，定时任务按北京时间触发。若 `.env` 的 `GSC_USE_PROXY` 指向本机代理，容器内请改写为 `http://host.docker.internal:7890`（compose 已加 `host-gateway` 映射）。
- 管理员忘记密码可在容器内重置：`docker compose exec gsc-workbench python scripts/reset_admin_password.py`。
- `.dockerignore` 已排除 `.env`、数据库、照片、日志与密钥，`.env` 不会打进镜像（由 compose `env_file` 运行时注入）。

---

## 日常使用

### 可视化控制面板（推荐）

双击项目根目录的 **`GSC工作台.exe`** 打开图形面板（也可在项目根执行 `pythonw scripts\launcher.py` 以源码方式启动）。面板自绘 UI、只依赖标准库，不需要额外安装任何东西。

| 功能 | 说明 |
| --- | --- |
| 启动 / 停止 / 重启服务 | 面板以独立子进程方式拉起 `web/app.py --port 8788`；面板退出不影响服务 |
| 打开 Web | 浏览器直达 `http://127.0.0.1:8788/`（服务未运行时会询问是否先启动） |
| 开机自启 | 写入 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\GSCWorkbench`，登录后自动起服务并收进托盘；启动时若发现自启项仍指向旧路径，会自动改写为当前启动方式 |
| 托盘常驻 | 关窗即缩到托盘；右键托盘图标可直接启停 / 重启 / 打开 Web；「退出（服务继续运行）」只关面板 |

几个约定：

- **exe 只是外壳**：`GSC工作台.exe`（PyInstaller 单文件、`--windowed` 无控制台、约 12 MB，由 `scripts/build_exe.py` 打包，不入库）内嵌 Python 与 tkinter，负责 UI / 托盘；**Web 服务仍用项目目录下装了 `requests / openpyxl` 的解释器**。因此 exe 必须留在项目根目录使用，不能单独拷走。重新打包：`python scripts/build_exe.py`。
- **解释器自动探测**：服务解释器按 `start.bat` 的顺序挑选，校验 `requests + openpyxl` 可用后使用，也可用环境变量 `GSC_PYTHON` 指定；打包版会跳过 exe 自身。
- **接管已有服务**：若服务是 `start.bat` 起的（端口已占用），面板打开后会直接显示「运行中 + PID」，停止 / 重启照常可用。
- **日志降级**：`start.bat` 用 `>>` 独占 `data/logs/web.log`，此时面板启动改用 `data/logs/web-<端口>.log`，日志区自动跟随切换。
- **图标**：`assets/gsc.ico` 由 Q 版立绘抠图后生成，含 16/20/24/32/40/48/64/128/256 九档，窗口 / 托盘 / exe 共用；文件缺失时面板退回内置占位图标，不会报错。面板启动失败会写 `data/logs/launcher_error.log` 并弹窗。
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

浏览器打开 `http://127.0.0.1:8788/`，先登录工作台（见下方「登录门禁」），左侧导航切换面板：

- **木片预约**：预约单列表 + 详情 + 供货跟踪（点卡片上的磅单区块直达），支持按单号 / 流水号 / 车牌 / 司机 / 供应商搜索；「已完成」tab 可按「已对账 / 未对账」筛选（按磅单日期是否落在「完成对账」已标记日期内判断）。
- **完成对账**：对账日历默认展示已对账日期与对账日期小字；点「编辑」后自选对账日期并选择日期范围标记 / 取消标记（上下游同时对账、不区分方向，另记录标记人与操作时间）+ 导出日志（谁在什么时候导出了什么范围的上游 / 下游对账单，导出成功自动留痕；可按类型筛选、搜索操作人 / 供应商并分页）。
- **定时任务**：统一同步的管理面板（仅管理员）。
- **接口测试**：登录状态检测与接口探测（仅管理员）。
- **供应商配置**：供货类型减价、结算单乙方信息（含**简称**，用于导出文件名）、合同编号、图标字与供货类型配色（仅管理员）。
- **用户管理**：新增 / 删除用户、编辑登录密码与角色类型（仅管理员）；管理员角色固定不可更改。

普通用户登录后可使用「木片预约」与「完成对账」，其余管理面板前端不展示、后端直接拦截。手机端导航改为底部标签栏，用户列表与供应商列表改为卡片布局。

也可在项目根执行 `scripts\start.bat` 启动（日志写入 `data/logs/web.log`，关窗口即停服务）。

### 登录门禁

工作台自带宽独立账号登录，保护本地数据不被他人访问：

- **初始账号**：首次访问登录页自动初始化内置管理员 `admin`；初始口令由 `web/auth_service.py` 的初始化逻辑设定，首次登录后必须立即在右上角头像抽屉修改。
- **记住密码 30 天**：勾选「记住密码」后，登录态保持 30 天免登录；不勾选则关闭浏览器即失效。
- **多端登录（最多 3 台）**：同一账号最多同时 3 台设备在线，每次登录签发独立 token；第 4 台登录时按登录时间淘汰最早的那台（第 1 台被挤下线），被挤下线的设备下一次请求会跳登录页并提示「该账号已在其他设备登录（最多同时 3 台），当前设备已被挤下线」。过期 / IP 变化 / 被踢的会话会被立即删除，不占用并发名额；并发名额按账号独立计算。
- **IP 绑定**：登录时固化客户端公网 IP（优先取 `X-Forwarded-For`，其次直连地址），访问 IP 变化即判定掉线、强制重新登录，防止会话被盗用。
- **接口权限**：业务页面、`/api/*` 与 `/photos/*` 均需登录；仅登录页资源与 `/api/auth/*` 认证接口放行。
- **角色权限**：账号分 `admin` / `user`。管理员可用全部面板与接口；普通用户仅限「木片预约」「完成对账」页面及其数据接口（`/api/orders`、`/api/order/*`、`/api/track/*`、`/api/export`、`/api/status`、`/api/reconcile/*`），访问管理页面会被重定向回木片预约，访问管理接口返回 403。用户管理在管理员面板的「用户管理」中操作；管理员角色固定不可降级，普通用户可升级为管理员；禁止删除当前账号和最后一个管理员。
- **个人资料**：登录后右上角显示用户头像与昵称（首字圆形徽标，昵称默认 admin 为「管理员」、其余为用户名），点击头像从右侧弹出抽屉，可查看账号信息、修改昵称与密码、退出登录；管理员和普通用户都能改自己的资料。已登录时改密码强制使用会话身份（忽略请求里的 username），防止越权改他人密码。**登录页不提供改密入口**，未登录调用改密接口返回 401；忘记密码由管理员在「用户管理」→「编辑」中设置新密码。
- **忘记密码**：
  - 普通用户忘记密码 → 管理员登录后到「用户管理」→「编辑」设置新密码。
  - **管理员忘记密码** → 管理员已是最高权限、无人可代重置，需在本机运行重置脚本（等价于拥有本机文件访问权）：
    ```bash
    python scripts/reset_admin_password.py                    # 交互式输入新密码（推荐，不回显）
    python scripts/reset_admin_password.py --password 新密码   # 命令行指定（密码会留在历史记录）
    python scripts/reset_admin_password.py --username 账号      # 重置指定账号（默认 admin）
    ```
    脚本与 Web 端用同一套哈希算法，重置后该账号所有会话立即失效、须用新密码重新登录；旧格式账号自动升级、角色与昵称保留。
- **认证数据**：账号（密码 PBKDF2-HMAC-SHA256 加盐哈希 + 角色 + 昵称）存 `data/logs/auth.json`，会话存 `data/logs/sessions.json`，均已在 `.gitignore` 排除，服务重启会话不丢。旧版纯哈希账号会自动识别为管理员、昵称回退「管理员」，无需迁移。
- **密码加密传输**：登录页先用 `/api/auth/pubkey` 取 RSA 公钥，用 WebCrypto 的 RSA-OAEP/SHA-256 加密密码后以 `password_enc` 密文 POST，后端用私钥解密再走 PBKDF2 校验。密钥对首次启动自动生成并持久化到 `data/logs/auth_rsa.pem`（已 gitignore），未上 HTTPS 时抓包也只能看到密文。
- **防暴力破解**：两级失败计数——同一「IP+账号」连续失败 5 次、或同一 IP 跨账号累计失败 20 次，锁定 15 分钟（锁定期直接拒绝、不校验密码，避免时序探测）；计数持久化到 `data/logs/auth_lockout.json`，重启不失效。
- **敏感接口限流**：改密码、新增/重置用户等敏感写接口统一限流，防止已登录会话被滥用高频写入。
- **在线会话管理**：用户管理页可查看全部会话的在线状态、来源 IP、登录/最后活跃/过期时间（同一账号的 3 台设备各占一行），管理员可按单条会话「踢出」某台设备，也可整账号踢出。**同一账号在别处的登录同样可踢**（含自己的另一台设备，当前这台除外）；整账号踢出会把自己也下线，所以仅对他人开放，且不能踢最后一个管理员。在线判定为 15 分钟内有请求。被踢设备下一次请求跳登录页并提示「已被管理员强制下线」。
- **Cookie Secure 标记**：随 `X-Forwarded-Proto` 动态给 `gsc_token` 加 `Secure` 标记，HTTPS 反代下 Cookie 不再明文回传；`gsc_core/http_utils.py` 已收紧 CORS（移除 `Access-Control-Allow-Origin: *`）。
- **会话凭据加密落盘**：GSC 登录 Cookie（`data/session_cookie.json`）落盘前先经跨平台 AES-256-GCM 加密（密钥存 `data/.gsc_cookie_key`，已 gitignore），防止明文文件被单独窃取后离线还原；兼容升级前的旧明文文件，下次保存自动迁移为密文。
- **反代头透传诊断**：新增管理员只读接口 `/api/diag/headers`，用于排查 1Panel/Nginx 是否正确透传 `X-Forwarded-For` / `X-Real-IP` / `X-Forwarded-Proto`（IP 绑定与 Secure 标记都依赖它）。HTTPS 反代部署与验证清单见 [docs/DEPLOY_CHECKLIST.md](docs/DEPLOY_CHECKLIST.md)。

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

木片预约页仅在「已完成」tab 右上角显示两个导出按钮；「进行中」tab 不显示。「已完成」tab 额外提供「已对账 / 未对账」筛选（`/api/orders?reconciled=yes|no`，仅作用于已完成分组，按磅单日期是否在 `reconcile_mark_day` 已标记日期内判断），导出不随该筛选收窄。导出固定取「已完成」数据，并沿用当前筛选条件（状态 + 品类 + 搜索词 + 日期范围，一次导全量，不受分页影响），接口为 `GET /api/export?...&format=...`。导出弹窗会先读取供应商列表；普通用户通过只读接口 `/api/export/suppliers` 获取，不会触发管理员接口的 403。

日期范围按弹窗里选中的类别取（`dateType`，默认 `create`）：`create` = 录单日期（预约单录入时间 `orders.created_time`），`pound` = 磅单日期（磅单入厂过磅时间 `track_pound.enter_time`，未过磅的单不命中）。

导出弹窗里的磅单日期用**与列表页同款的自定义日历**选择（月份导航 + 日期网格 + 区间高亮，未来日期置灰不可选，日期以 `mm.dd` 展示）；列表已按磅单日期筛选时会自动带入同一范围，仍可手动修改。且**磅单日期必填**——不选就点导出会提示「请先选择磅单日期范围」并拦截，避免误导出全部数据。结算单表头括号里的日期会跟随所选范围：单日显示 `2026.12.09`，跨日显示 `2026.11.26 - 2026.11.30`。若筛选结果为空，接口直接提示「没有获取到数据」，不再下发空 Excel；无明细时合计写数值 0 而非空范围 SUM 公式（修复 WPS 打开时的「公式引用范围无效」告警）。

| 按钮 | format | 模板 | 说明 |
| --- | --- | --- | --- |
| 导出下游对账单 | 缺省 / `duizhang` | 木片对账单 | 复刻模板（`2…对账单.xlsx`）：工作表顺序 = `对账单`（21 列含序号，整页由 A2 一个 `VSTACK/HSTACK` 动态数组公式从 `松木` / `杂木` / `桉木` 品类表溢出：表头 + 松木→杂木→桉木在前 + 合计行，B 列「合计」、F/I/K 求和；除 A2 外其余单元格留空（只铺样式）；补动态数组元数据 `cm="1"` + `xl/metadata.xml`，WPS/Excel 认作「A2 一格溢出」而非整片数组公式；`fullCalcOnLoad`；只存在一种品类时公式只引用那一张表，其它品名以数组常量嵌入）→ `松木` / `杂木` / `桉木` 品类表（无序号列，数据 + 备用空行 + 合计 E/H/J + 签名区；销售含税总价 J 列写公式 `=H*I`，未结算行留空）→ 每日送货单 `松 mm.dd` / `杂 mm.dd` / `桉 mm.dd`（车牌号码、结算重量，E7=`E9`、E9 引用发货日期单元格，明细不足 5 行补空行、合计不早于第 16 行）；**按导出数据里实际存在的品名建表，只存在某种品类就只加那一套**，其它品名只留在 `对账单` 里；未过磅订单占行但重量留空 |
| 导出上游对账单 | `settlement` | 木片结算单 | 复刻 `木片结算单（2026.11.30）.xlsx`：甲乙双方信息、合同编号、21 列、本期合计、盖章 / 经办人 / 审核；「已支付进度款 / 还应支付」留空手填；甲方名称与合同说明从 A 列起，A 列序号为 `=ROW()-4` 公式，含税总价为 `ROUND(H*I,2)` 公式，交易时间与 L3 结算日期均为 `yyyy/MM/dd` 日期格式；A、E–Q、S–T 列为常规格式，R 列宽 16 字符 |

导出文件名：
- 「导出下游对账单」（木片对账单）：**`{需方公司全称}yyyy.mm.dd-yyyy.mm.dd对账单.xlsx`**，如 `示例客户有限公司2026.12.13-2026.12.20对账单.xlsx`（单日只写一个日期；公司名取自登录账号公司，未取到用「客户公司」兜底；未传日期退回当天）。
- 「导出上游对账单」（木片结算单）：**`（供方简称-{需方简称}-{纸厂简称}）yyyy.mm.dd - yyyy.mm.dd 木片结算单.xlsx`**（单日只写一个日期，如 `（示例供方-需方-纸厂）2026.12.07 木片结算单.xlsx`）：日期取导出弹窗选中的磅单日期范围，供方简称取所选供应商配置的「简称」（未填则退回公司全称）；需方 / 纸厂简称在 `.env` 的 `GSC_SETTLE_BUYER_SHORT` / `GSC_SETTLE_MILL_SHORT` 配置（未配置时用 需方 / 纸厂 占位）。

---

## 目录结构

```
gsc-workbench/
├── .env                      # 账号密码 / 平台地址 / 导出业务名称（不提交）
├── .env.example              # 配置模板
├── requirements.txt          # 依赖：requests / openpyxl / pycryptodome
├── Dockerfile                # Docker 镜像（Python 3.12-slim + 时区 + 健康检查）
├── docker-compose.yaml       # 一键部署（/app/data 挂载宿主机 ./data）
├── .dockerignore             # 排除 .env / 数据 / 密钥 / 测试文档
├── GSC工作台.exe             # 面板 exe（打包产物，不入库；必须放项目根目录）
├── README.md
│
├── gsc_core/                # 核心库
│   ├── config.py             #   项目路径 / 平台地址（.env 的 GSC_BASE_URL）/ 配置读取
│   ├── storage.py            #   数据目录（data/）布局 + 旧路径自动迁移
│   ├── common.py             #   公共常量 + 凭据加载 + 列表翻页 + 数据库查询
│   ├── crypto_protocol.py    #   加密协议（AES-128-CBC + RSA）
│   ├── http_sso.py           #   浪潮 InspurId CAS 单点登录
│   ├── identity.py           #   当前用户 ID（登录后自动获取，抓取/加密共用）
│   ├── dpapi.py              #   会话凭据 AES-256-GCM 加密封装（跨 Windows/Linux）
│   ├── track.py              #   磅单字段 + 照片抓取核心（爬取 / 定时共用）
│   ├── deduct.py             #   质检扣点的统一映射（抓取 / 网站 / 导出共用）
│   ├── export_excel.py       #   Excel 导出（对账单 / 结算单）
│   ├── reconcile.py          #   完成对账：导出日志与已对账日期标记（按日、不分方向，SQLite 持久化）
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
│   ├── app.py                #   唯一 HTTP 入口（8788 端口），只负责路由 + 鉴权拦截
│   ├── auth_service.py       #   登录门禁：账号密码 / 角色 / 会话 Cookie / IP 绑定（纯标准库）
│   ├── orders_service.py     #   预约单列表 / 供货跟踪数据组装
│   ├── reconcile_service.py  #   完成对账：导出日志记录 / 查询 / 日期标记封装
│   ├── scheduler_service.py  #   定时任务执行逻辑
│   ├── session_service.py    #   登录会话检测与重登
│   ├── index.html            #   统一工作台外壳（左侧导航 + iframe + 登出入口）
│   ├── login.html            #   登录页（电脑 / 手机端响应式）
│   ├── orders_page.html      #   木片预约页
│   ├── reconcile_page.html   #   完成对账页（对账日历 + 导出日志）
│   ├── scheduler_page.html   #   定时任务面板
│   ├── test_page.html        #   登录状态测试页
│   ├── config_page.html      #   供应商配置页（仅管理员）
│   ├── users_page.html       #   用户管理页（仅管理员）
│   └── common.css            #   各页面共用的设计变量与组件样式
│
├── scripts/                  # 启动 / 开发 / 运维脚本
│   ├── start.bat             #   Windows 命令行启动服务（在项目根执行，日志 → data/logs/web.log）
│   ├── start.sh              #   Git Bash / Linux 下启动服务
│   ├── launcher.py           #   Windows 可视化控制面板源码（tkinter + 托盘）
│   ├── build_exe.py          #   一键打包 exe（PyInstaller，带图标与版本信息）
│   └── reset_admin_password.py  # 忘记管理员密码时，本机重置（见「登录门禁」）
├── docs/
│   ├── PROJECT_STRUCTURE.md  #   项目文件与内容结构（逐文件职责 / 分层依赖 / 改动落点）
│   ├── PROJECT_HANDOVER.md   #   换电脑恢复 + 全部会话改动总览（交接必读）
│   ├── EXPERIENCE.md         #   开发经验与踩坑记录（最终结论 + 可复用经验）
│   ├── SESSION_ARCHIVE.md    #   会话归档（按日期与时间线的结论 / 改动 / 提交）
│   ├── DOWNSTREAM_STATEMENT_CHANGES.md  # 下游对账单改动说明（版式 / 公式 / 验证）
│   ├── DEPLOY_CHECKLIST.md   #   HTTPS 反代部署与头透传验证清单
│   └── _source_evidence.md   #   字段与接口取值的源码级核查记录
├── assets/gsc.ico            #   面板 / exe / 托盘图标（九档）
├── tests/                    #   独立测试脚本（见「测试」）
│
├── data/                     # 运行数据（不提交）：数据库 / 照片 / 日志 / 凭据
│   ├── gsc_orders.db         #   SQLite 数据库
│   ├── images/               #   照片，每订单一文件夹（质检照片 + 过磅照片）
│   ├── logs/                 #   运行日志、工作台账号会话、数据库备份归档
│   ├── session_cookie.json   #   GSC 登录 Cookie（密文）
│   ├── .gsc_cookie_key       #   Cookie 加密密钥
│   └── gsc_meta.json         #   表单字段元数据快照（开发核查用）
```

> **分层约定**：`web/app.py` 只解析请求、调用 service、返回响应，不写业务逻辑；各 `*_service.py` 是纯逻辑模块，不依赖 HTTP 对象，可直接 import 测试。
>
> **数据目录**：本机与 Docker 目录布局一致（宿主机 `./data` 挂载到容器 `/app/data`）；旧版本放在项目根的 `gsc_orders.db` / `images/` / `logs/` / `.gsc_cookie_key` / `gsc_core/session_cookie.json` 由 `gsc_core/storage.py` 在首次启动时自动迁入 `data/`。
>
> **逐文件职责、模块依赖图、路由权限表、数据持久化清单与常见改动落点**见 [`docs/PROJECT_STRUCTURE.md`](docs/PROJECT_STRUCTURE.md)。

---

## 配置

平台地址、导出业务名称等运行时配置统一放在 `.env`（见「快速开始」），不写进源码；`gsc_core/config.py` 集中了可调参数：`BASE_URL`（读 `.env` 的 `GSC_BASE_URL`）、请求超时 30 秒、数据库与照片目录路径。改配置无需触碰业务逻辑。

- 状态码映射：`PREORDERSTATUS` 1=未取号、2=已取号、3=已入场、4=已完成；进行中 = `[1,2,3,7]`，已完成 = `[4,5,6]`。
- 照片目录：`.env` 里 `GSC_IMAGE_DIR` 可重新指定附件 / 照片存放目录，支持绝对路径（如 `D:\gsc-images`）或相对项目根的路径（如 `data/images`）；留空默认 `data/images/`。相对路径始终按项目根解析，与启动时的工作目录无关。
- 代理：`.env` 里 `GSC_USE_PROXY` 直接填写代理地址即可让 GSC 请求走代理，如 `http://127.0.0.1:7890`、`socks5://127.0.0.1:7890`（socks5 需装 `PySocks`）；留空 / `0` 为强制直连（默认，推荐）。旧写法 `1` 仍兼容，表示跟随系统 / 环境变量代理。从带 `HTTP_PROXY` 的终端启动时若误走本机代理，单张照片可能拖几分钟甚至 502，一轮刷新会像卡死——遇到这种情况显式直连即可。

---

## 核心机制

### 质检扣点口径

字段来源经**登录 GSC 抓取表单设计元数据**核实（接口 `MobileForm/getAll?styleId=6db5f9d8-...`），为官方字段定义而非推测：

| 类型 | 字段 | 说明 |
| --- | --- | --- |
| 扣点**率**（仅质检参考，不进结算） | LARGEAREA / BARK / INEPTMATERIAL / BAMBOOCHIPS / BAMBOOJOINT / SHAVINGS | 过大片 / 树皮 / 腐材 / 杂木片 / 竹节 / 竹屑 |
| 扣点**值**（结算口径，真正扣重） | UDEC11 / 12 / 14 / 16 / 17 / 18 / 19 / 20 / 21 | 过大片 / 木屑碎末 / 树皮树枝 / 木节 / 腐材 / 杂物 / 杂物个数 / 非合约木片 / 超大片 |
| 「量」字段（非扣点） | UDEC1 / UDEC2 | 杂物个数 / 非针叶木木片量 |

- 网站详情页「质检扣点」区域取扣点**值**，映射集中在 `gsc_core/deduct.py` 的 `quality_deduct_values()`（deduct1~9），抓取 / 网站共用。
- **对账单 / 结算单的扣点列走独立口径** `statement_deduct_values()`（`gsc_core/deduct.py`）：直接取磅单 UDEC 原始字段，其中「非合约木片」取 `UDEC2`（非针叶木木片量），过大片/木屑/树皮/木节/腐材/杂物取 `UDEC11/12/14/16/17/18`。依据 2026-12-12 用官方对账单（示例纸厂-示例客户 11.26-11.30 / 12.01-12.06）逐列比对磅单接口实时值，13 列全部吻合。
- 采用**多候选兼容**：新字段优先（UDEC11/20），旧值回退（如非合约木片 11 月在 deduct6），绝不使用存「率」的 deduct2/3/5 列。
- `UDEC1/UDEC2` 是「量」不是「扣点」——但注意官方对账单的「非合约木片」列绑的是 `UDEC2`（量），与质检扣点「非合约木片扣点」`UDEC20` 是不同字段，不可混用。
- 验证：11 月基准 56 笔 392/392 全吻合；12 月新数据 UDEC11/UDEC20 正确取到。
- **结算重量 = 司磅重量 ×（1 − 总扣点 / 100）**，司磅重量取 `NETWEIGHT`（净重），56/56 验证。

> **扩展扣点（页面展示口径，不进结算）**：官方磅单页按「产品类型」互斥展示两组扣点，且仅 `STATUS=="9"`（已确认）才显示——木片类（`PAPERTYPE` 非竹类）显示 9 个基础扣点 + `UDEC34` 发霉发黑片扣点；竹类（`PAPERTYPE=b5f9abcb-...`）显示 `UDEC27/26/22/25/23/21` 六个竹类扣点；`STATUS!="9"`（未确认）时两组都不显示。这些字段由 `gsc_core/deduct.py` 的 `bamboo_deduct_values()` 从 `extra_fields` 取原始值，供货跟踪页 `build_track` 按产品类型/状态动态拼装「质检扣点」区块（`web/orders_service.py` 的 `_deduct_section`），仅用于页面展示，不进对账单 / 结算。

### 页面字段对齐官方

- 供货跟踪页（磅单 `styleId=6db5f9d8`）与预约单详情页（`styleId=af530589`）的字段 label、展示顺序、取值均以 GSC 表单设计元数据 `MobileForm/getAll` 的 `ControlConfig.label` 与 `LayoutConfig.childs` 为唯一权威来源，抓取结果见 `data/gsc_meta.json`。
- 关键 label：磅单 `SOURCEID_CUSTOMERID_NAME`=供应商、`PAPERTYPE_NAME`=结算品类、`UDEC20`=非合约木片扣点、`QUALIFIEDPROPORTION`=合格比例%、`SOURCEID_NETWEIGHT`=净重（结算）；预约单 `VENDOR_NAME`=往来单位、`ORGANIZATION_NAME`=厂名、`BILLDATE`=到货日期、`BILLTYPE_NAME`=预约类型、`PRODUCTTYPE_NAME`=预约产品、`CARNUM`=车辆牌照、`REMARK`=货主、`UTEXT1`=是否含票（0 否 / 1 是）。
- 预约单「包数 / 排数 / 包型装车方式」仅「废纸预约」类型显示（官方 `hide` 条件），`CREATOR`（创建人）不在官方展示列表内。
- 供货跟踪页逐字段 `hide` 条件（官方 `ControlConfig.express.hide` 1:1 复现，见 `web/orders_service.py` 的 `_field_visible` / `_deduct_section`）：
  - `净重` 两个字段互斥——`NETWEIGHT`（司磅净重）在 `CALCULATESTATUS=="9"`（计算完成）时隐藏；`SOURCEID_NETWEIGHT`（结算净重）在 `QUALITYINSPECTIONSTATUS!="9"`（质检未完成）时隐藏。
  - `结算重量(UDEC3)` / `结算金额(UDEC4)` / `总扣点(TOTALDEDUCTIONPOINTS)` / `水分(MOISTURE)` 仅在 `STATUS=="9"`（已确认）时显示。
  - `结算价格(SETTLEMENTPRICE)` / `合格比例%(QUALIFIEDPROPORTION)` 无 `hide` 条件，恒显示。

核查全过程见 [`docs/_source_evidence.md`](docs/_source_evidence.md)。

### 结算价格口径

- 「含税单价」= GSC 结算价格 − 5（`SETTLE_PRICE_ADJUST = -5`）；「含税总价」导出时写为**公式** `=ROUND(H行*I行,2)`（H = 结算重量、I = 含税单价），改重量/单价后自动重算；未结算（缺重量或单价）的行留空不写公式。结算重量本身不做舍入。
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

**逻辑测试**（用临时 SQLite 库 / 占位数据造场景，不碰真实数据）：

```bash
python tests/test_deduct_mapping.py       # 扣点字段映射
python tests/test_identity.py             # 用户 ID 自动注入（无需 .env 配置）
python tests/test_proxy.py                # GSC_USE_PROXY 代理地址解析（http/socks5/省略协议）
python tests/test_date_filter.py          # 日期筛选口径（录单 / 磅单）
python tests/test_auth_sessions.py        # 多端会话上限 / 按会话踢出 / 失效原因
python tests/test_settlement_layout.py    # 结算单版式 + 导出文件名 + 供应商简称
python tests/test_statement_sheets.py     # 下游对账单附加表：品类表 + 每日送货单 + 动态数组
python tests/test_reconcile.py            # 完成对账：导出日志 / 已对账日期标记 / 旧表迁移
python tests/test_sync_lock.py            # 单写锁互斥 / 过期抢占 / 身份校验
python tests/test_skip_classify.py        # 跳过原因分类 / 同轮去重 / 覆盖
python tests/test_write_scope.py          # 各来源写边界
python tests/test_voided_hidden.py        # 作废单隐藏
python tests/test_unsettled_voided.py     # 未结算队列中排除作废单
python tests/test_idempotent.py           # 幂等写入
python tests/test_unified_sync.py         # 统一同步来源分流 / 早停
python tests/test_data_dir.py             # 数据目录 data/ 布局 / 旧路径自动迁移 / 路径环境变量覆盖
```

**Golden 基准比对**（比对当前库内容与基准快照）：

```bash
python tests/test_golden.py               # 比对，返回码 0 表示通过
python tests/test_golden.py --update      # 刷新基准，仅在确认当前数据正确时用
python tests/test_golden_sensitivity.py   # 基准敏感度测试
```

> Golden 若报「有改写」，多为结算回填 / 源端修正导致基准快照较旧；确认数据无误后再 `--update`。基准快照 `tests/fixtures/golden_snapshot.json` 含真实磅单数据，已 gitignore 不入库，本地首次用 `python tests/test_golden.py --update` 生成。

---

## 数据库与备份约定

主库 `data/gsc_orders.db` 主要表：`orders`（预约单）、`track_pound`（磅单 + photo_count）、`task_state`（任务状态）、`sync_lease` / `sync_receipt` / `sync_skip_log`（同步锁与留痕）、`order_status_event`（状态审计）、`reconcile_export_log` / `reconcile_mark_day`（完成对账的导出日志与逐日已对账标记，首次访问「完成对账」或发生导出时自动建表；旧版分方向 `(day, direction)` 标记表会自动合并迁移为按日单表，旧按日表会自动补 `reconciled_on` 对账日期列并回填）。

改表结构或批量改数据前**先备份到 `data/logs/db-backups/`**（不要放项目根目录）：

```bash
mkdir -p data/logs/db-backups
cp data/gsc_orders.db data/logs/db-backups/gsc_orders.db-$(date +%Y%m%d-%H%M)-<改动简述>
```

保留最近 5 份即可；`data/` 已在 `.gitignore` 中。根目录若出现 `gsc_orders.db-before-<功能>-<时间>` 形文件，属开发期回滚点，程序不读取，确认主库 `pragma integrity_check` 为 `ok` 且订单数 ≥ 各备份后可直接删除。

---

## 注意事项

- 对 GSC 平台**全程只读**；本地数据库与照片是唯一写入目标。
- `GSC工作台.exe` 不能脱离项目目录单独运行——服务依赖目录内的 `web/app.py` 与带 `requests / openpyxl` 的 Python 解释器。
- `.env`、`data/`（数据库 `gsc_orders.db`、`images/`、`logs/`、会话凭据与密钥）、`*.exe`、导出文件、`tests/fixtures/golden_snapshot.json` 均已 gitignore，不会被误提交。
- 源码、测试与文档不含真实公司名、平台域名、合同号、车牌与单号；真实运行时配置只放本地 `.env`。
- 日志：面板写 `data/logs/web-<端口>.log` 或 `data/logs/web.log`，面板自身错误写 `data/logs/launcher_error.log`。

---

## 版本历史

| 版本 | 日期 | 说明 |
| --- | --- | --- |
| [v1.3.0](https://github.com/AidanAllen/gsc-workbench/releases/tag/v1.3.0) | 2026-12-24 | 新增「完成对账」页（对账日历 / 已对账标记 / 导出日志）与「已完成」已对账筛选；下游对账单按品类生成品类表 + 每日送货单，主表 A2 动态数组公式；上游结算单版式与文件名完善（`=ROW()-4`、`=ROUND(H*I,2)`、日期格式、常规格式列）；供应商简称字段；导出弹窗带入列表磅单日期并以 `mm.dd` 展示；同账号最多 3 台并发、按单条会话踢出与失效原因提示；清理死代码与重复逻辑；敏感配置外置到 `.env`、真实 golden 快照移出仓库、代码与文档脱敏；补充 4 个测试脚本。 |
| [v1.2.0](https://github.com/AidanAllen/gsc-workbench/releases/tag/v1.2.0) | 2026-12-12 | 安全加固（登录暴力破解锁定、密码 RSA 加密传输、敏感接口限流、CORS 收紧、Cookie Secure、会话凭据 AES-GCM 加密、在线会话管理与踢出、反代头诊断）；导出增强（结算单表头日期跟随筛选范围、磅单日期必填、空数据拦截、无明细合计公式修复、日历组件复用）；筛选下推 SQL 与 LIKE 通配符转义；用户胶囊移入侧边栏、面板可见性广播停/启轮询、切回木片预约自动刷新。 |
| [v1.1.0](https://github.com/AidanAllen/gsc-workbench/releases/tag/v1.1.0) | 2026-12-10 | 登录门禁与角色权限、用户编辑弹窗、手机端底部导航与卡片布局、供应商图标字与供货类型配色、导出限定「已完成」并修复弹窗与权限、管理员角色固定、日期筛选测试与管理员密码重置脚本。 |
| [v1.0.1](https://github.com/AidanAllen/gsc-workbench/releases/tag/v1.0.1) | 2026-12-09 | 首个可视化工作台面板 Release，提供完整可运行包。 |
