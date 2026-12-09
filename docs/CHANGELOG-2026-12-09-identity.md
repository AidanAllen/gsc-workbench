# 变更说明：用户 ID 自动获取（2026-12-09）

> 对应提交：`c73d9c0` — `feat: 用户 ID 登录后自动获取，.env 无需配置 GSC_CREATOR_ID`
> 仓库：`AidanAllen/gsc-workbench`（原 `gsc-login`）
> 影响范围：所有使用 GSC 抓取 / Web 工作台 / 定时任务的环境

---

## 一句话摘要

GSC 当前用户 ID（`GSC_CREATOR_ID`，同时用作请求里的 `userToken`）现在**登录成功后自动从 GSC 接口获取**，
`.env` 里不再需要手工配置；换浪潮账号时也不用再手动改 ID。

---

## 背景与问题

原先用户 ID 是模块导入时从 `.env` 读出的静态常量：

- 每次换账号 / 换环境，都要手工把新的 36 位 UUID 填进 `.env`，容易漏填或填错；
- 新同事部署时不知道这个 ID 从哪来，是常见的上手卡点；
- 抓取侧和加密侧各自持有同一份值，存在两处不一致的风险。

实际上 GSC 登录后调用 `/api/runtime/sys/v1.0/userinfos/data` 就能拿到 `userInfo.id`，
且已实测与原先手工配置的值逐字符一致（`userInfo.userId` 同值）。因此改为自动获取。

---

## 改动明细

| 文件 | 改动 |
|---|---|
| `gsc_login/identity.py` | **新增**。用户身份的单一可信来源：线程安全地保存 / 读取当前用户 ID；`ensure_from_session()` 从已登录会话拉取 ID，接口失败时静默保留旧值，不清空。 |
| `gsc_login/http_sso.py` | 登录的两条成功分支（复用已有会话、全新登录）都触发自动获取。 |
| `gsc_login/common.py` | 删除静态 `USER_TOKEN` 常量；抓列表、按单号查询、构造 `functionid` / `FContext` 时统一改为 `identity.get_creator_id()` 动态读取。 |
| `gsc_login/track.py` | 磅单抓取侧同样改为动态读取，不再 import 静态 `USER_TOKEN`。 |
| `gsc_login/config.py` | `CREATOR_ID` 降级为"尚未登录时的兼容回退"，正常留空即可。 |
| `.env.example` | `GSC_CREATOR_ID` 标注为可选 / 回退项。 |
| `README.md` | 配置章节、目录树、模块说明同步更新。 |
| `tests/test_identity.py` | **新增**，12 项断言：写入读取、字段回退（`id` / `userId`）、接口失败保留旧值、单一来源等。 |
| `.gitattributes` | `.env.example` 固定 LF，消除 Windows 下的换行警告。 |

**顺带修复**：批量替换 `USER_TOKEN` 时，`fetch_orders_by_billcodes()` 漏了变量赋值会触发 `NameError`；
现有测试未覆盖该函数，核对代码差异时发现并补上，已用真实登录实测按单号查询验证。

---

## 团队需要做什么

1. **拉取最新 `main`**（需包含 `c73d9c0`）。
2. **`.env` 里的 `GSC_CREATOR_ID` 可以删掉**——留着也无害，仅作为"尚未登录却要发请求"时的回退。
3. **以后换账号只需改 `INSPUR_USERNAME` / `INSPUR_PASSWORD`**，用户 ID 会在登录时自动获取，不用再手填 UUID。
4. 确认 `.env` 中 `INSPUR_USERNAME` / `INSPUR_PASSWORD` 正确；登录失败时身份保持为空或旧值，后续抓取请求会失败，属预期行为。
5. 如使用 Windows 面板：项目目录不变，双击 `GSC工作台.exe` 照常使用。

> 补充：`GSC_USE_PROXY` 与本次改动无关。它默认关闭（直连 GSC），只有网络强制走代理时才在 `.env` 填 `1`。

---

## 验证结果

- **9 个逻辑测试全部通过，共 215 项断言**（含新增的 12 项身份测试）。
- **端到端实测**：临时配置中去掉 `GSC_CREATOR_ID` → 登录前身份为空；登录后自动拿到正确 ID，
  `common` 与 `track` 两侧读取一致；真实列表请求正常返回数据，按单号查询也正常。
- **代码健壮性**：全部模块 `py_compile` 通过；`identity` 用锁保护，接口异常不会清空已有 ID。
- **golden 基准**：仍报历史数据"字段被改写"，内容为扣重从占位零回填、结算字段源端修正，
  属旧快照与生产库的差异，与本次改动无关（本次未改任何数据库写入逻辑），**未擅自刷新基准**。

---

## 兼容性 / 回退

- 向后兼容：`.env` 中保留 `GSC_CREATOR_ID` 仍生效，作为未登录时的回退值。
- 回退方案：如需恢复旧行为，把 `http_sso.py` 中的自动获取调用去掉，并在 `.env` 配回 `GSC_CREATOR_ID` 即可。
- 无数据库结构变更，无需迁移数据。

---

## 相关近期改动（供一并同步）

| 提交 | 内容 |
|---|---|
| `c73d9c0` | 本次改动：用户 ID 自动获取 |
| `b9fd932` / `dfd1ca7` / `b16b058` | `.gitattributes` 统一 LF / CRLF 规则，消除换行警告 |
| `9d689ea` | 仓库改名 `gsc-login` → `gsc-workbench`，旧地址自动跳转 |
| `8fc8c8c` | `requirements.txt` 补充遗漏的 `pycryptodome` 运行时依赖 |
| `5f7a779` | 重写 README，理顺结构 |
| `557b041` | 整理根目录：脚本归入 `scripts/`、文档归入 `docs/` |

发布产物：GitHub Release `v1.0.1` 提供完整可运行包 `GSC-Workbench-v1.0.1-full.zip`
（含 exe + 源码 + 部署说明；`.env` / 数据库 / 照片不含在内）。
