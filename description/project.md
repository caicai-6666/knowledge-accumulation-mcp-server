# 知识沉淀MCP Server

> **适用范围：** 本文件定义 `知识沉淀MCP Server`（`knowledge-accumulation-mcp-server`）的定位、系统边界、核心流程与全局阅读入口。所有正式开发前必须先阅读本文件。

---

## 1. 项目定位

`知识沉淀MCP Server` 是面向多业务应用复用的通用工具 MCP Server 后端服务，基于 `Python 3.12 + FastAPI + MCP SDK（mcp==2.3.0）+ LangGraph` 构建。整体采用**混合模式（通用能力下沉 + 专用能力自治）**：

- **通用工具封装与按需调取**：集中封装跨项目高度通用的工具能力（已落地第 1–3 梯队及钉钉通知共 9 个通用工具），避免各业务项目重复开发，支持上游应用或 Agent 按需发现与调用；
- **纯执行与单状态边界**：本服务只负责工具执行与单次请求-响应返回（`json_response=True`），每个工具仅通过 MCP `meta` 声明单一执行状态文案（`progress.type` 与 `progress.message`）；会话鉴权、私有审计、工作区集成及前端 SSE 状态推送均由各业务应用侧统一绑定；
- **业务专用工具自治边界**：涉及读写业务应用自有数据库、特定业务规则或强业务耦合的专用操作，由各业务应用在内部自行实现与维护，不侵入本服务；
- **工程化治理能力**：统一提供工具参数 JSON Schema 契约校验（`schema_guard`）、面向模型的独立工具反馈渲染、安全脱敏与审计留痕能力。

---

## 2. 核心职责与系统边界

| 参与方 | 职责定位 | 数据与接口边界 |
| --- | --- | --- |
| `知识沉淀MCP Server`（本服务） | 维护跨项目通用 MCP 工具、进程内 LRU 缓存池与提示词编排能力，以及本服务自身的配置与审计记录 | 仅暴露已注册的 9 个通用 MCP 工具与 `description/api/` 约定的接口；暂缓 PDF 查看工具；不直接读写任何业务应用的私有数据库 |
| 上游业务应用 / MCP 客户端 / Agent Host | 按需调取本服务的通用工具，并在应用内部自行实现专用工具（如操作自有 DB、特殊业务操作） | 负责混合编排“本服务通用工具 + 应用内部专用工具”；客户端传入的操作者字段不得直接用于本服务授权判定 |
| 外部依赖服务与运行时环境 | 提供 DeepSeek Search/Responses API、vLLM MLLM 推理接口、LibreOffice + `Noto Sans CJK SC` 文档转换能力，以及可选钉钉开放平台连接与固定出口代理基座 | 跨系统调用必须遵循超时、并发上限、SSRF 防护与失败脱敏契约（见 [外部服务适配与运行时依赖](capability/infrastructure/external-services-and-runtime.md)） |

---

## 3. 核心业务流程与状态主线

```mermaid
flowchart LR
    A[POST /mcp Streamable HTTP] --> B[严格 Schema 与 extra=forbid 校验]
    B --> C[app/tool 调用 app/agent 与 app/service]
    C --> D[进程内 LRU 池与外部服务受控执行]
    D --> E[独立只读渲染钩子生成 TextContent/ImageContent]
    E --> F[返回结构化结果 structuredContent]
```

- **权威状态**：所有状态变更仅在服务层校验并原子提交后生效（例如搜索翻页与网页翻页的延迟游标提交、外部专家会话的单轮失败完整回滚），不得把未校验的外部文本或模型输出当作权威结果。
- **进程内缓存池与资源释放**：无状态 HTTP 模式下，搜索结果集（`WebSearchPool`）、网页快照（`WebPageViewer`）与外部专家会话（`ExternalExpertSessionPool`）通过 `RegisteredServerResources` 绑定到具体 `MCPServer` 实例，在 FastAPI `lifespan` 退出时统一执行 `aclose()` 释放。

---

## 4. 全局开发与质量原则

1. **契约先行**：变更对外接口、MCP 工具 Schema、核心数据字段或环境变量时，必须在同一变更中同步更新 `description/`、`.env.example` 与验收记录。
2. **分层单向依赖**：遵循 `router -> service -> repository / infrastructure`，`app/tool` 调用 `app/agent` 与 `app/service` 并复用校验逻辑，禁止数据层或基础设施层反向依赖路由层。
3. **数据目录严格隔离**：真实运行数据仅写入 `data/`；测试使用 `tests/fixtures/` 与 `tests/tmp/`；实验产物留存 `experiment/`。
4. **安全与脱敏**：日志与对外错误响应禁止包含原始凭据、个人隐私信息或内部异常堆栈。

---

## 5. 文档与阅读入口

| 目标 | 推荐入口 |
| --- | --- |
| 了解代码协作与开发硬性规范 | [`AGENTS.md`](../AGENTS.md) |
| 浏览全库文档目录与专题索引 | [项目文档导航](readme.md) |
| 编写、命名或审查描述文档 | [文档撰写风格手册](documentation.md) |
| 查看系统总体分层、Schema 校验与生命周期设计 | [MCP Server 系统架构](architecture/system/mcp-server-architecture.md) |
| 查看外部接口契约与接入方式 | [API 接口总览](api/readme.md) |
| 查看功能上线六维验收标准 | [通用验收清单](standard/acceptance.md) |
| 设计与分析技术验证实验 | [实验验证规范](standard/experiment.md) |
| 新增或修改模型提示词与工具参数 | [提示词工程规范](standard/prompt-engineering.md) |
| 设计多轮 Agent 上下文与记忆生命周期 | [多轮 Agent 上下文与记忆管理规范](standard/agent-context-management.md) |
| 设计或改造面向模型的工具反馈正文 | [工具反馈渲染规范](standard/tool-feedback.md) |

---

## 6. 待业务负责人确认清单

> 初始化与第 1–3 梯队工具落地阶段的关键事项状态如下：

| 待确认项 | 当前状态 | 负责方 |
| --- | --- | --- |
| 项目名称与混合模式职责边界（通用工具下沉、应用专用工具自治） | 已确认（知识沉淀MCP Server） | 项目负责人 |
| MCP 传输模式与 SDK 选型 | 已确认（Python 3.12 + FastAPI + 官方 `mcp==2.3.0` `MCPServer`，Streamable HTTP 无状态模式，默认 `/mcp`，端口 `22100`，请求体上限默认 `64 MiB`） | 项目负责人 |
| 通用工具落地与 PDF 查看工具边界 | 已落地共 9 个通用工具（`get_current_time`、`calculate_date`、`search_web`、`view_web_search_results`、`open_web_page`、`ask_external_expert`、`continue_external_expert`、`file_conversion`、`send_dingtalk_work_notification`）；PDF 查看工具（`pdf_open`、`pdf_page` 等）明确暂缓 | 项目负责人 |
| 统一认证方式（Bearer Token / 网关鉴权）与外部依赖契约 | 已对接中间件平台注册与心跳（`mcp-server`，未配置可离线）；`/mcp` 入站 Bearer 鉴权暂不拦截，后续按需开启；外部依赖契约已按 DeepSeek / vLLM / LibreOffice 落地，并已备妥钉钉企业内部应用核心连接与固定出口代理基础设施（未配置凭据时离线不影响启动） | 项目负责人 |
| 持久化存储选型（如有跨进程共享需求）与并发/降级策略 | 当前第 2 梯队缓存池采用进程内内存 LRU；后续如需跨实例共享再由架构/运维确认 | 待指定 |
