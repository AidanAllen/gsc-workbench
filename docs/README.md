# GSC 工作台 · 文档索引

> 本页是 `docs/` 目录的总入口，列出每份文档的定位、适用对象与「何时读」，方便快速定位。
> 仓库与使用说明见 [`../README.md`](../README.md)；GitHub：https://github.com/AidanAllen/gsc-workbench

## 文档总览

| 文档 | 定位 | 适用对象 | 何时读 |
| --- | --- | --- | --- |
| [`PROJECT_STRUCTURE.md`](PROJECT_STRUCTURE.md) | 项目文件与内容结构：逐文件职责、分层依赖、路由权限矩阵、数据持久化清单、常见改动落点 | 开发 / 维护 | 改代码前了解「改哪里、动什么」 |
| [`PROJECT_HANDOVER.md`](PROJECT_HANDOVER.md) | 换电脑恢复 + 全部会话改动总览 + 关键决策 | 接手者 / 换环境 | 换电脑、新同事接手 |
| [`EXPERIENCE.md`](EXPERIENCE.md) | 按主题归类的最终正确结论与可复用踩坑经验 | 开发 / 维护 | 遇到同类坑、想知道「为什么这么做」 |
| [`SESSION_ARCHIVE.md`](SESSION_ARCHIVE.md) | 2026-12-06 ~ 12-19 按日期与时间线的会话归档 | 回顾 / 追溯 | 查某次改动的时间线、提交哈希 |
| [`DOWNSTREAM_STATEMENT_CHANGES.md`](DOWNSTREAM_STATEMENT_CHANGES.md) | 下游对账单导出改动说明（品类表 / 每日送货单 / A2 动态数组公式） | 开发 / 业务对接 | 对账导出相关改动与验证 |
| [`DEPLOY_CHECKLIST.md`](DEPLOY_CHECKLIST.md) | 1Panel / Nginx HTTPS 反代部署与头透传验证清单 | 运维 / 上线 | 公网部署、Cookie Secure / IP 绑定排障 |
| [`_source_evidence.md`](_source_evidence.md) | 字段与接口取值的源码级核查记录 | 开发 | 核对字段口径、接口参数依据 |

## 阅读路径建议

1. **先用**：直接读 [`../README.md`](../README.md)（快速开始、日常使用、配置）。
2. **改代码前**：读 [`PROJECT_STRUCTURE.md`](PROJECT_STRUCTURE.md) 的「常见改动落点」。
3. **换电脑 / 交接**：读 [`PROJECT_HANDOVER.md`](PROJECT_HANDOVER.md)。
4. **踩坑 / 追根因**：读 [`EXPERIENCE.md`](EXPERIENCE.md)，需要时间线再翻 [`SESSION_ARCHIVE.md`](SESSION_ARCHIVE.md)。
5. **上线部署**：读 [`DEPLOY_CHECKLIST.md`](DEPLOY_CHECKLIST.md)。
6. **对账导出改动**：读 [`DOWNSTREAM_STATEMENT_CHANGES.md`](DOWNSTREAM_STATEMENT_CHANGES.md)。

## 文档分工（避免重复）

- **时间线归档**（`SESSION_ARCHIVE.md`）只做「按日期的结论/改动/提交」；**主题化经验**（`EXPERIENCE.md`）只做「最终正确结论 + 可复用踩坑」，不复制已推翻的中间结论；**交接**（`PROJECT_HANDOVER.md`）面向「恢复与决策总览」；**结构**（`PROJECT_STRUCTURE.md`）面向「代码地图」。
- 原始每日日志保留在 `.workbuddy/memory/`（本地，不提交 git），`docs/` 是提炼后的仓库内可查版本。
