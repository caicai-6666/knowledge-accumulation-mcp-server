# MCP Server 与运维接口 API

本文件描述 `知识沉淀MCP Server` 对外暴露的统一 MCP 协议端点与非协议运维接口契约。本地默认基础地址为 `http://127.0.0.1:22100`（可通过 `APP_PATH_PREFIX` 与 `MCP_MOUNT_PATH` 配置）。

## 接口目录

| 接口 | 方法 | 完整路径 |
| --- | --- | --- |
| [MCP Streamable HTTP 统一端点](#mcp-streamable-http-统一端点) | `POST` | `{APP_PATH_PREFIX}{MCP_MOUNT_PATH}` |
| [服务健康检查](#服务健康检查) | `GET` | `{APP_PATH_PREFIX}/health` |

---

## MCP Streamable HTTP 统一端点

- **方法与完整路径**：`POST {APP_PATH_PREFIX}{MCP_MOUNT_PATH}`（本地默认 `POST /mcp`）
- **接口用途**：遵循 MCP（Model Context Protocol）Streamable HTTP 传输规范的统一 JSON-RPC 2.0 入口，承载协议握手（`initialize`）、能力发现（`tools/list`）与工具调用（`tools/call`）。

### 认证与授权

- **认证方式**：已对接 `middleware-service` 平台注册与后台心跳保活（默认平台代号 `mcp-server`，未配置时可安全离线运行）；`/mcp` 入站请求暂未启用 Bearer Token 拦截，现阶段依赖内网隔离与 `MCP_ALLOWED_HOSTS` / `MCP_ALLOWED_ORIGINS` 白名单保护，后续按需开启统一鉴权校验。
- **权限范围**：仅暴露已在 `app/tool/registry.py` 注册的 9 个通用工具，不接受客户端传入未注册方法或越权访问业务私有库。

### 请求参数

- **Path 参数**：无。
- **Query 参数**：无。
- **Header 参数**：
  - `Content-Type`（`string`，必填）：固定为 `application/json`。
  - `Accept`（`string`，必填）：需包含 `application/json`（官方 MCP 客户端默认携带 `application/json, text/event-stream`）。
- **Body 参数（`application/json`）**：标准 JSON-RPC 2.0 请求对象（请求体字节上限受 `MCP_MAX_REQUEST_BODY_BYTES` 约束，默认 `67108864` / `64 MiB`）。

| 字段 | 类型 | 必填 | 默认值 | 约束与业务含义 |
| --- | --- | --- | --- | --- |
| `jsonrpc` | `string` | 是 | 无 | 固定为 `"2.0"` |
| `id` | `string \| int` | 否 | 无 | 请求关联标识；通知类消息（如 `notifications/initialized`）不携带 |
| `method` | `string` | 是 | 无 | MCP 协议方法名，如 `initialize`、`tools/list`、`tools/call` |
| `params` | `object` | 否 | `{}` | 方法对应的结构化参数对象 |

### 成功响应

- **状态码**：`200 OK`
- **媒体类型**：`application/json`
- **多模态返回说明**：所有工具均返回 `TextContent`（模型可读正文）与 `structuredContent`（程序消费结果）；其中 `open_web_page` 在第 1 页且存在选中图片时，会在 `result.content` 中紧随 `TextContent` 附带若干 `ImageContent`（`mimeType: "image/png"`）。

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "result": {
    "content": [
      {
        "type": "text",
        "text": "### 当前时间\n\n状态：查询成功\n当前时间：2026-11-24T11:25:30.123+08:00\n时区：北京时间（UTC+08:00）\n星期：星期二"
      }
    ],
    "structuredContent": {
      "current_time": "2026-11-24T11:25:30.123+08:00",
      "timezone": "UTC+08:00",
      "weekday": "星期二"
    },
    "isError": false
  }
}
```

### 错误响应

| 场景 | HTTP 状态码 | 协议/业务错误表现 | 调用方处理动作 |
| --- | --- | --- | --- |
| 请求 `Host` 头不在 `MCP_ALLOWED_HOSTS` 白名单内 | `421` | `Invalid Host header` | 检查调用方使用的服务域名/端口或网关转发 `Host`，将其显式加入 `MCP_ALLOWED_HOSTS` 后重试 |
| 请求 `Origin` 头不在 `MCP_ALLOWED_ORIGINS` 白名单内 | `403` | `Invalid Origin header` | 核对请求 `Origin` 来源并将其显式加入 `MCP_ALLOWED_ORIGINS` 后重试 |
| 请求体超过 `MCP_MAX_REQUEST_BODY_BYTES` 上限 | `413` | `Request body too large` | 默认上限为 `67108864`（`64 MiB`）；缩小 `file_conversion` 单次 Base64 载荷或调整部署配置 |
| JSON-RPC 报文格式非法 | `400` | JSON-RPC `Parse error` / `Invalid Request` | 检查请求体语法与必填头后重试 |
| 调用未注册的工具名 | `200` | `result.isError = true`，`content` 返回受控错误提示 | 先调用 `tools/list` 确认可用工具清单 |
| 工具入参 Schema 校验失败 | `200` | `result.isError = true`，`content` 返回字段级修正方向 | 按 Schema 提示修正入参（禁止未定义额外字段）后重试 |

### 请求示例

推荐使用官方 Python MCP 客户端（`mcp>=2.3.0`）直连：

```python
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

async with streamable_http_client("http://127.0.0.1:22100/mcp") as (read_stream, write_stream):
    async with ClientSession(read_stream, write_stream) as session:
        await session.initialize()
        result = await session.call_tool("get_current_time", {})
        print(result.content[0].text)
```

### 行为与边界

- **无状态并发访问**：服务默认以 `MCP_STATELESS_HTTP=true` 运行，支持多业务应用高并发无状态访问与水平扩展，无需跨请求维持粘性会话；进程内第 2 梯队缓存池在单实例内存内维护并在 FastAPI `lifespan` 关闭时释放。
- **DNS Rebinding 防护契约**：服务固定启用 `TransportSecuritySettings(enable_dns_rebinding_protection=True)`，并受 `MCP_ALLOWED_HOSTS` 与 `MCP_ALLOWED_ORIGINS` 约束（默认放行 `127.0.0.1:*`、`localhost:*`、`[::1]:*`、`host.docker.internal:*`，禁止使用单独通配符 `*`）；跨容器或经网关调用时，必须按部署拓扑补充对应 `Host`（如 `172.17.0.1:*`、`backend:*`）与 `Origin`。
- **请求体大小上限**：官方 `mcp==2.3.0` 默认请求体上限为 `4 MiB`（`4194304` 字节）；本服务通过 `MCP_MAX_REQUEST_BODY_BYTES`（默认 `67108864` / `64 MiB`）透传至 `streamable_http_app(max_request_body_size=...)`，以支持 `file_conversion` 多兆 Base64 文档传输。
- **关联文档**：[MCP Server 系统架构](../architecture/system/mcp-server-architecture.md) | [当前时间查询通用工具](../capability/application/current-time-tool.md) | [精确日历计算通用工具](../capability/application/date-calculator-tool.md) | [联网搜索与网页正文读取工具](../capability/application/web-research-tools.md) | [外部专家咨询通用工具](../capability/application/external-expert-tools.md) | [文档转换与 PDF 无损压缩工具](../capability/application/file-conversion-tool.md) | [钉钉工作通知通用工具](../capability/application/dingtalk-work-notification-tool.md) | [外部服务适配与运行时依赖](../capability/infrastructure/external-services-and-runtime.md) | [工具反馈渲染规范](../standard/tool-feedback.md)。

---

## 服务健康检查

- **方法与完整路径**：`GET {APP_PATH_PREFIX}/health`（本地默认 `GET /health`）
- **接口用途**：供本地调试、容器探针或监控系统检查服务存活状态及已注册的通用工具清单。

### 认证与授权

- **认证方式**：无需认证（仅返回脱敏基础状态，不泄露密钥或内部配置）。
- **权限范围**：公开健康检查端点。

### 请求参数

- **Path 参数**：无。
- **Query 参数**：无。
- **Header 参数**：无。
- **Body 参数**：无请求体。

### 成功响应

- **状态码**：`200 OK`
- **媒体类型**：`application/json`

```json
{
  "status": "ok",
  "service": "knowledge-accumulation-mcp-server",
  "mcp_endpoint": "/mcp",
  "tool_count": 9,
  "tools": [
    "ask_external_expert",
    "calculate_date",
    "continue_external_expert",
    "file_conversion",
    "get_current_time",
    "open_web_page",
    "search_web",
    "send_dingtalk_work_notification",
    "view_web_search_results"
  ]
}
```

### 错误响应

| 场景 | HTTP 状态码 | 业务错误码 | 调用方处理动作 |
| --- | --- | --- | --- |
| 服务未就绪或进程异常 | `503` / 连接失败 | 无 | 等待启动完成或排查容器日志 |

### 请求示例

```bash
curl -X GET "http://127.0.0.1:22100/health"
```

### 行为与边界

- 只读接口，无副作用，响应不依赖外部数据库或模型服务；`tools` 字段始终按工具名称字典序排列。
- 关联文档：[通用验收清单](../standard/acceptance.md)。
