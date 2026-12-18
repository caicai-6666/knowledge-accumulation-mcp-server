# 项目文档导航

> **说明：** 本页是 `知识沉淀MCP Server` 文档的统一入口。新增或修改专题文档时，请按 [文档撰写风格手册](documentation.md) 选择分类并同步更新本页；**尚未建立的专题不预留无效链接**。

---

## 从哪里开始

| 当前目标 | 建议阅读 |
| --- | --- |
| 首次了解项目、准备本地环境与启动服务 | [仓库 README](../README.md) |
| 了解开发强约束、代码分层与协作约定 | [项目开发规范](../AGENTS.md) |
| 了解项目定位、系统边界与已落地工具清单 | [项目说明](project.md) |
| 查看系统总体分层、Schema 校验与生命周期设计 | [MCP Server 系统架构](architecture/system/mcp-server-architecture.md) |
| 新建、修改、命名或审查项目文档 | [文档撰写风格手册](documentation.md) |
| 查找服务前缀、全局约定或编写新接口文档 | [API 接口总览](api/readme.md) 与 [接口契约样板](api/template.md) |
| 查看外部依赖适配器、字体/LibreOffice 依赖与环境变量 | [外部服务适配与运行时依赖](capability/infrastructure/external-services-and-runtime.md) |
| 定义数据库表、状态机、DTO 或存储契约 | [数据契约样板](architecture/data/template.md) |
| 编写新业务场景与能力说明文档 | [业务能力样板](capability/application/template.md) |
| 执行功能上线前六维验收 | [通用验收清单](standard/acceptance.md) |
| 设计评估实验并追加 `analysis.md` | [实验验证规范](standard/experiment.md) |
| 新增或修改模型提示词与工具参数 Schema | [提示词工程规范](standard/prompt-engineering.md) |
| 设计多轮 Agent 上下文分层与失败轨迹清理 | [多轮 Agent 上下文与记忆管理规范](standard/agent-context-management.md) |
| 设计工具结构化结果与模型可读正文分离渲染 | [工具反馈渲染规范](standard/tool-feedback.md) |

---

## 目录结构

```text
description/
  project.md                 项目定位、系统边界与全局阅读入口
  documentation.md           文档组织、命名、排版与维护规范
  readme.md                  文档统一导航（本文件）
  standard/                  跨模块开发、验收、实验与 AI/Agent 规范
  api/                       面向外部调用方的接口契约（mcp-server.md 等）
  architecture/
    system/                  跨模块系统边界与生命周期（mcp-server-architecture.md）
    workflow/                多步骤状态流转或独立工作流文档包
    data/                    持久化存储、DTO 与数据契约
  capability/
    application/             第 1–3 梯队通用工具能力说明
    infrastructure/          外部依赖、运行时依赖与配置说明（external-services-and-runtime.md）
```

`description/` 根目录固定仅保留 `project.md`、`documentation.md` 与 `readme.md` 三个文件；`architecture/` 与 `capability/` 根目录不直接平铺文档。

---

## 规范索引

- [文档撰写风格手册](documentation.md)：约束文档命名、分层、排版、API 目录格式与零死链维护。
- [通用验收清单](standard/acceptance.md)：覆盖正常路径、越权边界、重复并发、中断重启、外部超时与回滚脱敏。
- [实验验证规范](standard/experiment.md)：规定实验方案、运行产物契约与只追加 `analysis.md` 分析格式。
- [提示词工程规范](standard/prompt-engineering.md)：规定模型视角隔离、稳定前缀与 JSON Schema 字段描述标准。
- [多轮 Agent 上下文与记忆管理规范](standard/agent-context-management.md)：规定六层上下文生命周期与纠错轨迹清理协议。
- [工具反馈渲染规范](standard/tool-feedback.md)：规定程序结构化结果与模型可读正文分离及渲染钩子设计。

---

## 样板与接口入口

- **API 接口**：[API 接口总览](api/readme.md) | [MCP Server 与运维接口](api/mcp-server.md) | [接口契约样板](api/template.md)
- **系统架构与数据契约**：[MCP Server 系统架构](architecture/system/mcp-server-architecture.md) | [数据契约样板](architecture/data/template.md)
- **应用能力（跨项目通用工具）**：[当前时间查询通用工具](capability/application/current-time-tool.md) | [精确日历计算通用工具](capability/application/date-calculator-tool.md) | [联网搜索与网页正文读取工具](capability/application/web-research-tools.md) | [外部专家咨询通用工具](capability/application/external-expert-tools.md) | [文档转换与 PDF 无损压缩通用工具](capability/application/file-conversion-tool.md) | [钉钉工作通知通用工具](capability/application/dingtalk-work-notification-tool.md) | [业务能力样板](capability/application/template.md)
- **基础设施与运行时**：[外部服务适配与运行时依赖](capability/infrastructure/external-services-and-runtime.md)

---

## 导航维护约定

1. 新建文档前先确认阅读目的，再归入对应目录（不要机械镜像代码目录结构）。
2. 一项规则或契约只保留一份主文档，其余文档使用相对链接引用。
3. 新增、移动或重命名文档时，必须同步更新本导航页与所有入站相对链接，确保零死链。
