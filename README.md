# GSC 工作台

[![Release](https://img.shields.io/github/v/release/AidanAllen/gsc-workbench?label=release)](https://github.com/AidanAllen/gsc-workbench/releases)
[![Python](https://img.shields.io/badge/python-3.8%2B-blue.svg)](https://www.python.org/)
[![GitHub Repo](https://img.shields.io/badge/GitHub-AidanAllen%2Fgsc--workbench-blue.svg)](https://github.com/AidanAllen/gsc-workbench)

从 GSC 平台抓取「木片预约单 / 磅单 / 质检与过磅照片」，落库到本地 SQLite，并提供一个纯本地的网页工作台做展示、定时同步和 Excel 对账结算单导出。

**全程纯 HTTP 接口实现，零浏览器 / 零 CDP**，对 GSC 平台只读，不新增、不修改、不删除任何线上数据。

- **可视化面板**：Windows 一键启停 / 重启 / 打开网页 / 开机自启 / 托盘常驻，双击 `GSC工作台.exe` 即用。
- **统一同步**：一个定时任务搞定「进行中订单刷新 + 已完成磅单增量抓取」，带跨进程单写锁与幂等保护。
- **对账 / 结算单导出**：按当前筛选条件导出，严格复刻线下 Excel 模板与计重、计价口径。

> **当前版本**：`v1.3.0`（2026-12-24） · [GitHub Releases](https://github.com/AidanAllen/gsc-workbench/releases)。详见文末[版本历史](#版本历史)。

---

## 目录

- [快速开始](#快速开始)
- [主要功能](#主要功能)
- [配置](#配置)
- [核心口径](#核心口径)
- [测试](#测试)
- [目录结构](#目录结构)
- [文档索引](#文档索引)
- [版本历史](#版本历史)

---

## 快速开始

### 1. 安装依赖

```bash
pip install -r requirements.txt
```

运行时依赖仅三个：`requests`（抓取 / 登录）、`openpyxl`（导出 Excel）、`pycryptodome`（磅单字段解密，缺失则核心模块无法 import）。Python 3.8+ 均可；打包 exe 另需 `pyinstaller`（仅构建用）。

### 2. 配置凭据

复制 `.env.example` 为 `.env`，填写浪潮 GSC 账号与平台地址：

```ini
INSPUR_USERNAME=<浪潮账号手机号>
INSPUR_PASSWORD=<浪潮账号密码>
GSC_BASE_URL=<GSC 平台地址，如 http://gsc.example.com:3905>
```

其余均为可选（结算单简称、代理、数据路径等），留空即用默认值。**用户 ID 无需配置**：登录后自动获取并注入，换账号自动更新。

> `.env` 含明文密码，已 gitignore，**切勿提交或外发**。代码只读取 `INSPUR_USERNAME / INSPUR_PASSWORD`（浪潮 InspurId 单点登录）。

### 3. 启动

Windows 日常使用直接双击项目根目录的 **`GSC工作台.exe`**，点面板里的「打开 Web」即可，浏览器访问 `http://127.0.0.1:8788/`。也可命令行启动：

```bash
python web/app.py              # 默认 127.0.0.1:8788
python web/app.py --port 9000  # 换端口
```

> **运行数据分两处存放**：`data/` 放数据库、日志、工作台账号与 GSC 会话凭据（体积小、适合频繁备份）；项目根 `images/` 放质检 / 过磅照片（体积大，可独立放到别的磁盘或单独备份）。备份或换机带上 `data/`、`images/` 与 `.env` 即可。旧版本散落在项目根的同类数据、以及曾放在 `data/images/` 的照片都会在首次启动时自动归位（幂等、不覆盖已有文件）。

### 4. Docker Compose 部署（Linux / NAS / 服务器）

```bash
cp .env.example .env
docker compose up -d --build   # 构建镜像并后台启动
docker compose ps              # healthy 即就绪
```

- 数据持久化：`./data:/app/data`（数据库 / 日志 / 账号 / 凭据）与 `./images:/app/images`（照片）分别挂载，目录布局与本机一致，重建 / 升级容器不丢数据；宿主机路径可在 `.env` 用 `GSC_HOST_DATA_DIR` / `GSC_HOST_IMAGES_DIR` 覆盖（默认 `./data`、`./images`，照片可指向独立磁盘如 `/vol2/1000/data/gsc/images`），容器内路径不变。
- 非 root 运行：应用进程为 `appuser`（1000:1001，对应 fnOS 的 `admin` 用户）；容器入口脚本 `docker-entrypoint.py` 在 root 启动时自动把挂载卷 `./data`、`./images` 属主修正为 1000:1001 再降权，NAS 上一般无需手工 `chown`（若在 compose 中强制 `user: "1000:1001"`，仍需先 `chown -R 1000:1001 data images`）。
- 端口默认只绑定 `127.0.0.1`，供同机 Nginx / 1Panel 反代；局域网 / 公网直连在 `.env` 加 `GSC_BIND_ADDR=0.0.0.0`，换端口用 `GSC_PORT`。端口映射同时覆盖 IPv4 与 IPv6（IPv6 绑定由 `GSC_BIND_ADDR6` 控制，默认 `::1` 仅本机，公网 IPv6 直连设 `::`）。
- 时区固定 `Asia/Shanghai`，定时任务按北京时间触发。容器内走宿主机代理时用 `http://host.docker.internal:7890`，代理在别的电脑则直接填其 IP。
- 基础镜像与构建依赖默认走国内源（基础镜像 `docker.m.daocloud.io`，apt / pip 用 `mirrors.aliyun.com`）；某个源不可用时可临时覆盖，如 `docker compose build --build-arg PYTHON_IMAGE=python:3.12-slim`。

部署细节、HTTPS 反代与头透传验证见 [docs/DEPLOY_CHECKLIST.md](docs/DEPLOY_CHECKLIST.md)。

---

## 主要功能

**网页工作台**（登录后左侧导航切换）：

| 页面 | 说明 | 权限 |
| --- | --- | --- |
| 木片预约 | 预约单列表 + 详情 + 供货跟踪；按单号 / 流水号 / 车牌 / 司机 / 供应商搜索；「已完成」可按已对账筛选 | 全员 |
| 完成对账 | 对账日历 + 已对账日期标记 + 导出日志（谁何时导出了什么范围的对账单） | 全员 |
| 定时任务 | 统一同步的管理面板 | 管理员 |
| 接口测试 | 登录状态检测与接口探测 | 管理员 |
| 供应商配置 | 供货类型减价、结算单乙方信息（含简称）、合同编号、配色 | 管理员 |
| 用户管理 | 增删用户、改密码与角色 | 管理员 |

**登录门禁**：独立账号体系，PBKDF2 密码哈希 + RSA-OAEP 密文传输 + Cookie 会话 + IP 绑定；同账号最多 3 台并发（可单条踢出）；两级防暴力破解锁定 + 敏感接口限流。首次访问自动初始化 `admin`，须立即改密。完整规则见 [docs/PROJECT_STRUCTURE.md](docs/PROJECT_STRUCTURE.md) 的登录门禁章节。

**定时同步**：默认一张「统一同步」任务，cron `0 8-23 * * *`，在网页「定时任务」面板管理；重启自动恢复任务。

**Excel 导出**：「已完成」tab 提供下游对账单 / 上游结算单两个导出按钮，按当前筛选与磅单日期范围导出。版式与公式详见 [docs/DOWNSTREAM_STATEMENT_CHANGES.md](docs/DOWNSTREAM_STATEMENT_CHANGES.md)。

---

## 配置

运行时配置集中在 `.env`（见快速开始），`gsc_core/config.py` 集中可调参数。常用项：

| 变量 | 作用 | 默认 |
| --- | --- | --- |
| `GSC_BASE_URL` | GSC 平台地址 | 必填 |
| `GSC_USE_PROXY` | 代理地址（`http://...` / `socks5://...`） | 直连 |
| `GSC_IMAGE_DIR` | 照片目录（本机运行用；Docker 部署留空） | `images/`（项目根） |
| `GSC_HOST_DATA_DIR` / `GSC_HOST_IMAGES_DIR` | Docker 宿主机挂载路径（仅 compose 插值，容器内路径不变） | `./data` / `./images` |
| `GSC_DB_PATH` / `GSC_LOGS_DIR` / `GSC_SESSION_COOKIE_PATH` / `GSC_COOKIE_KEY_PATH` | 数据库 / 日志 / 会话凭据 / 密钥路径 | 均在 `data/` |
| `GSC_SETTLE_BUYER_SHORT` / `GSC_SETTLE_MILL_SHORT` | 结算单文件名里的需方 / 纸厂简称 | 占位 |
| `GSC_HOST` / `GSC_PORT` / `GSC_BIND_ADDR` / `GSC_BIND_ADDR6` | 监听地址 / 端口 / Docker IPv4 绑定 / Docker IPv6 绑定 | `127.0.0.1` / `8788` / `127.0.0.1` / `::1` |

完整环境变量清单见 [docs/PROJECT_STRUCTURE.md](docs/PROJECT_STRUCTURE.md)。

---

## 核心口径

- **质检扣点**：字段来源经 GSC 表单元数据核实；扣点「值」进结算，「率」仅作质检参考。映射集中在 `gsc_core/deduct.py`。
- **结算重量** = 司磅重量 ×（1 − 总扣点 / 100），司磅重量取净重 `NETWEIGHT`。
- **结算价格**：含税单价 = GSC 结算价格 − 5（仅木片结算单；对账单用原值），含税总价写为 `=ROUND(H*I,2)` 公式。
- **统一同步**：单写锁 + 幂等 + 写边界 + 留痕 + 状态跃迁审计 + 未结算兜底重抓（作废单不进队列）。
- **逆向接口**：照片列表 / 下载、磅单加密字段的接口与参数记录在 `gsc_core` 抓取模块中。

字段映射、公式与口径的源码级核查见 [docs/_source_evidence.md](docs/_source_evidence.md)；开发踩坑见 [docs/EXPERIENCE.md](docs/EXPERIENCE.md)。

---

## 测试

`tests/` 下为**独立可运行的脚本**（不用 pytest），分两类：

```bash
# 逻辑测试（临时 SQLite / 占位数据，不碰真实数据）
python tests/test_deduct_mapping.py   # 扣点映射
python tests/test_identity.py         # 用户 ID 自动注入
python tests/test_proxy.py            # 代理地址解析
python tests/test_date_filter.py      # 日期筛选口径
python tests/test_auth_sessions.py    # 多端会话 / 踢出
python tests/test_settlement_layout.py # 结算单版式 / 文件名
python tests/test_statement_sheets.py  # 对账单品类表 / 送货单 / 动态数组
python tests/test_reconcile.py        # 完成对账
python tests/test_sync_lock.py        # 单写锁
python tests/test_skip_classify.py    # 跳过原因分类
python tests/test_write_scope.py      # 写边界
python tests/test_voided_hidden.py    # 作废单隐藏
python tests/test_unsettled_voided.py # 未结算排除作废单
python tests/test_idempotent.py       # 幂等写入
python tests/test_unified_sync.py     # 统一同步分流 / 早停
python tests/test_data_dir.py         # data/ 布局 / 迁移 / 路径覆盖

# Golden 基准比对
python tests/test_golden.py            # 比对当前库与基准快照
python tests/test_golden.py --update   # 刷新基准（确认数据无误后）
```

> 全部逻辑测试脚本清单以 `tests/` 目录为准，测试约定见 [docs/EXPERIENCE.md](docs/EXPERIENCE.md)。

---

## 目录结构

```
gsc-workbench/
├── .env / .env.example        # 运行时配置（.env 不入库）/ 配置模板
├── requirements.txt           # 依赖：requests / openpyxl / pycryptodome
├── Dockerfile                 # 镜像（Python 3.12-slim + 时区 + 健康检查）
├── docker-compose.yaml        # 一键部署
├── docker-entrypoint.py       # 容器入口：修正挂载卷属主后降权为 appuser 运行
├── .dockerignore              # 排除 .env / 数据 / 密钥 / 测试文档
├── GSC工作台.exe              # 面板 exe（打包产物，不入库；须在项目根目录）
│
├── gsc_core/                  # 核心库：配置 / 抓取 / 加密 / 导出 / 调度 / 对账 / 单写锁
├── crawler/                   # 命令行抓取：fetch_orders.py / fetch_track.py
├── web/                       # HTTP 服务：app.py（路由）+ 各 *_service.py + 8 个页面
├── scripts/                   # 启动 / 开发 / 运维脚本：start.bat / start.sh / launcher.py / build_exe.py / reset_admin_password.py
├── docs/                      # 文档（见文档索引）
├── assets/gsc.ico             # 面板 / exe / 托盘图标
├── tests/                     # 独立测试脚本
│
├── data/                      # 运行数据（不入库）：数据库 / 日志 / 会话凭据
└── images/                    # 照片（不入库）：质检 / 过磅照片，按订单号分文件夹（与 data/ 分开）
```

> 逐文件职责、模块依赖图、路由权限表、数据持久化清单与常见改动落点，见 [docs/PROJECT_STRUCTURE.md](docs/PROJECT_STRUCTURE.md)。

---

## 文档索引

- [项目文件与内容结构](docs/PROJECT_STRUCTURE.md) — 逐文件职责 / 分层依赖 / 路由权限 / 改动落点
- [项目交接与恢复指南](docs/PROJECT_HANDOVER.md) — 换电脑 / 新环境必读
- [文档索引](docs/README.md) — docs/ 全部文档的定位与入口一览
- [开发经验与踩坑记录](docs/EXPERIENCE.md) — 字段口径 / 环境坑 / 测试约定
- [下游对账单改动说明](docs/DOWNSTREAM_STATEMENT_CHANGES.md) — 版式 / 公式 / 验证 / 已知差异
- [HTTPS 部署与反代头透传清单](docs/DEPLOY_CHECKLIST.md) — 上线部署验证
- [源码级字段映射与公式核查](docs/_source_evidence.md) — 字段与接口取值核查
- [会话归档](docs/SESSION_ARCHIVE.md) — 2026-12-06 ~ 12-19 每日会话结论与提交时间线

---

## 版本历史

| 版本 | 日期 | 说明 |
| --- | --- | --- |
| [v1.3.0](https://github.com/AidanAllen/gsc-workbench/releases/tag/v1.3.0) | 2026-12-24 | 新增「完成对账」页与「已完成」已对账筛选；下游对账单按品类生成品类表 + 每日送货单、A2 动态数组公式；上游结算单版式与文件名完善；供应商简称；多端登录（最多 3 台、可按单条会话踢出）；清理死代码、敏感配置外置到 `.env`、代码与文档脱敏。 |
| [v1.2.0](https://github.com/AidanAllen/gsc-workbench/releases/tag/v1.2.0) | 2026-12-12 | 安全加固（暴力破解锁定、密码 RSA 加密传输、敏感接口限流、CORS 收紧、Cookie Secure、会话凭据 AES-GCM 加密、在线会话管理与踢出）；导出增强；筛选下推 SQL 与 LIKE 转义。 |
| [v1.1.0](https://github.com/AidanAllen/gsc-workbench/releases/tag/v1.1.0) | 2026-12-10 | 登录门禁与角色权限、用户编辑、手机端底部导航与卡片布局、供应商图标字与配色、导出限定「已完成」、管理员密码重置脚本。 |
| [v1.0.1](https://github.com/AidanAllen/gsc-workbench/releases/tag/v1.0.1) | 2026-12-09 | 首个可视化工作台面板 Release，提供完整可运行包。 |
