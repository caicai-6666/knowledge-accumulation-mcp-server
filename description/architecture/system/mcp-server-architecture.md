# MCP Server 系统架构

> **适用范围：** 本文说明 `知识沉淀MCP Server` 的单向分层约束、工具注册与 Schema 自检机制、独立只读反馈渲染管线、进程内有状态缓存池生命周期以及能力排除边界。

---

## 1. 单向分层与目录职责

服务基于 `Python 3.12 + FastAPI + mcp==2.3.0 + LangGraph` 实现，采用严格单向依赖分层，禁止基础设施层或数据服务层反向依赖路由层：

```mermaid
flowchart TD
    A[app/main.py 与 app/router/health.py] --> B[app/tool/registry.py]
    B --> C[app/tool/* 通用工具封装与渲染钩子]
    C --> D[app/agent/* 多步编排与子图]
    C --> E[app/service/* 核心领域逻辑与 LRU 缓存池]
    D --> E
    E --> F[app/infrastructure/* 外部服务客户端与适配]
    C --> G[app/schema/* 严格 Pydantic v2 契约]
    E --> G
    F --> H[app/config/* 环境变量解析与校验]
```

| 层级目录 | 核心职责 | 典型模块 |
| --- | --- | --- |
| `app/config/` | 解析与校验环境配置，声明默认值与安全边界 | `server.py`、`deepseek.py`、`mllm.py`、`file_conversion.py`、`middleware.py`、`dingtalk_proxy.py`、`dingtalk.py` |
| `app/infrastructure/` | 外部模型、搜索、DoH DNS、中间件协议、钉钉连接与并发限流适配器 | `deepseek.py`、`web_mllm.py`、`public_dns.py`、`model_concurrency.py`、`json_codec.py`、`middleware.py`、`dingtalk_http.py`、`pinned_proxy.py`、`dingtalk.py` |
| `app/schema/` | 严格输入/输出 DTO（`extra="forbid"`、全字段非空 `description`） | `time.py`、`date_calculator.py`、`web.py`、`external_expert.py`、`file_conversion.py`、`dingtalk_work_notification.py` |
| `app/service/` | 领域核心逻辑、进程内内存 LRU 缓存池、中间件会话管理与可复用转换库 | `time_service.py`、`date_calculator_service.py`、`web_search_service.py`、`web_page_service.py`、`external_expert_service.py`、`dingtalk_work_notification_service.py`、`middleware_session.py`、`file_conversion/` |
| `app/agent/` | 复杂 Agent 工作流与多步子图编排（`__init__.py` 不预加载子包防循环导入） | `web_page/`、`external_expert/` |
| `app/tool/` | 全部对外注册的通用 MCP 工具、单一状态元数据、只读渲染钩子与 Schema 校验 | `base.py`、`schema_guard.py`、`registry.py`、`current_time.py`、`date_calculator.py`、`web_search.py`、`web_page.py`、`external_expert.py`、`file_conversion.py`、`dingtalk_work_notification.py` |
| `app/router/` & `app/main.py` | FastAPI `lifespan`、`/health` 运维接口与 `/mcp` Streamable HTTP 挂载 | `health.py`、`main.py` |

---

## 2. 工具注册、Schema 自检与单状态渲染契约

1. **统一注册中心（`app/tool/registry.py`）**：`create_mcp_server()` 按梯队顺序注册第 1–3 梯队及钉钉工作通知共 9 个通用工具（`get_current_time`、`calculate_date`、`search_web`、`view_web_search_results`、`open_web_page`、`ask_external_expert`、`continue_external_expert`、`file_conversion`、`send_dingtalk_work_notification`），并支持通过关键字参数注入测试替身或隔离缓存池。
2. **启动期契约拦截（`app/tool/schema_guard.py`）**：每次构建 `MCPServer` 时运行 `validate_tool_schemas()`，强制要求：
   - 工具名称非空且唯一；
   - 工具总体 `description` 非空；
   - `meta.progress` 为合法 `ToolProgress`（`type` 属于 `{'thinking', 'online-search', 'external-expert', 'project-assistant', 'local-search', 'a2a', 'boardcast'}`，`message` 以 `'正在'` 开头且后续非空、长度 `<= 2000`）；
   - 所有带 `properties` 的对象声明 `additionalProperties=False`（由 `_StrictArgModelBase` 统一注入 `extra="forbid"`），且全部嵌套属性、`$ref` 目标与动态字典 `additionalProperties` 值 Schema 具备非空 `description`。
3. **执行与渲染分离（`app/tool/base.py`）**：每个工具通过 `register_rendered_tool()` 绑定 `executor` 与独立只读 `renderer`。`executor` 仅返回 `ToolOutcome(status, data, is_error)`；`renderer` 只消费已确认的 `ToolOutcome`，输出 `TextContent`（必要时附带 `ImageContent`），不触发额外查询或暴露原始异常堆栈。

---

## 3. 进程内缓存池与生命周期管理

为适配 `MCP_STATELESS_HTTP=true` 下的多实例隔离与并发安全，第 2 梯队服务状态通过进程内内存 LRU 缓存池维护，并与宿主 `MCPServer` 实例绑定：

| 资源组件 | 绑定载体 | 容量与关键机制 | 关闭清理行为 |
| --- | --- | --- | --- |
| `WebSearchPool` | `RegisteredServerResources.search_pool` | `capacity=10`、`page_size=5`、HMAC-SHA256 `display_id` 与延迟游标提交 | `search_pool.close()` 清空快照、审计队列并轮换密钥 |
| `WebPageViewer` | `RegisteredServerResources.page_viewer` | `capacity=10`、`page_chars=3000`、按事件循环隔离异步锁、失败回滚游标 | `page_viewer.close()` 清空页面缓存、无正文计数与作用域集合 |
| `ExternalExpertSessionPool` | `RegisteredServerResources.expert_pool` | `capacity=10`、`max_rounds=20`、`max_history_chars=100_000`、在途 `busy` 锁 | `await expert_pool.aclose()` 清空会话并关闭池自建 `DeepSeekClient` |
| `DingTalkWorkNotificationService` | `RegisteredServerResources.dingtalk_notification_service` | 按需校验 `DINGTALK_*` 与 `DINGTALK_AGENT_ID`、惰性创建 `DingTalkClient`、区分不确定发送状态 | `await dingtalk_notification_service.aclose()` 关闭自建 `DingTalkClient`（不关闭外部注入实例） |

`app/tool/registry.py` 通过 `WeakKeyDictionary[MCPServer, RegisteredServerResources]` 索引每个服务实例的资源句柄，并暴露 `get_registered_resources(server)`；`app/main.py` 在 FastAPI `lifespan` 启动期先调用 `await middleware_session.start()`（若已配置 `MIDDLEWARE_BASE_URL` 与 `MIDDLEWARE_SECRET`，则以 `MiddlewareSessionService` 执行 `middleware-service` 平台注册登录与后台心跳保活；未配置时安全降级为离线运行），再进入 `async with mcp_server.session_manager.run()`；关闭期在 `finally` 分支（等待 `session_manager` 退出并排空在途请求后）依次尝试调用 `await tool_resources.aclose()` 与 `await middleware_session.close()`，确保即使其中某项关闭抛错，其余资源仍被尝试释放。

---

## 4. 安全边界、请求体上限与能力排除

- **DNS Rebinding 防护与 Host / Origin 白名单**：`app/main.py` 通过 `TransportSecuritySettings(enable_dns_rebinding_protection=True, ...)` 启用 SDK 传输安全保护，并由 `MCP_ALLOWED_HOSTS` / `MCP_ALLOWED_ORIGINS`（默认允许 `127.0.0.1:*`、`localhost:*`、`[::1]:*`、`host.docker.internal:*`，禁止通配全部 `*`）控制可信调用来源；非法 `Host` 由 SDK 中间件直接返回 HTTP `421`（`Invalid Host header`），非法 `Origin` 返回 HTTP `403`（`Invalid Origin header`）。
- **HTTP 请求体上限**：`mcp==2.3.0` 默认限制为 `4 MiB`（`4194304` 字节）。本服务通过 `ServerSettings.mcp_max_request_body_bytes`（环境变量 `MCP_MAX_REQUEST_BODY_BYTES`，默认 `67108864` / `64 MiB`）配置 `streamable_http_app(max_request_body_size=...)`，使 `file_conversion` 的多兆 Base64 载荷能够正常到达工具校验层，超限请求由 SDK 中间件直接返回 HTTP `413`。
- **明确暂缓与排除项**：本服务**禁止注册或暴露任何 PDF 查看工具**（如 `pdf_open`、`pdf_page`、`view_project_file`、`view_session_file`、`view_group_file`），且不配置或引入 `PDF_MAX_VISUAL_TOKENS_PER_PAGE`。内部 `app/service/file_conversion/pdf_open.py` 仅作为底层 PDF 可打开性与页数校验原语使用。

---

## 5. 关联文档

- [项目说明](../../project.md) | [MCP Server 与运维接口 API](../../api/mcp-server.md)
- [提示词工程规范](../../standard/prompt-engineering.md) | [工具反馈渲染规范](../../standard/tool-feedback.md) | [多轮 Agent 上下文与记忆管理规范](../../standard/agent-context-management.md)
- [外部服务适配与运行时依赖](../../capability/infrastructure/external-services-and-runtime.md)
