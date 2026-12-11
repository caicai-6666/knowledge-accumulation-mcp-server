# API 接口总览

本文件汇总 `知识沉淀MCP Server`（`knowledge-accumulation-mcp-server`）的所有对外接口契约。服务统一使用可配置路径前缀 `{APP_PATH_PREFIX}` 挂载 MCP 端点 `{APP_PATH_PREFIX}{MCP_MOUNT_PATH}`（本地默认 `/mcp`）与运维健康检查端点 `{APP_PATH_PREFIX}/health`（本地默认 `/health`），默认响应媒体类型为 `application/json`。

> **说明：** 机器可读 Schema 由运行时 MCP `tools/list` 清单或 OpenAPI（`/openapi.json` 与 `/docs`）提供；本目录维护跨接口业务语义、错误约定与可复制调用示例，两者变更时必须同步。

---

## 接口目录

| 接口 | 方法 | 完整路径 |
| --- | --- | --- |
| [MCP Streamable HTTP 统一端点](mcp-server.md#mcp-streamable-http-统一端点) | `POST` | `{APP_PATH_PREFIX}{MCP_MOUNT_PATH}` |
| [服务健康检查](mcp-server.md#服务健康检查) | `GET` | `{APP_PATH_PREFIX}/health` |
| [接口契约编写样板（新增接口请复制改名）](template.md#示例接口名称) | `POST` | `{APP_PATH_PREFIX}/example/{resource_id}` |

---

## 通用约定

1. **基础访问地址**：本地默认地址为 `http://127.0.0.1:22100`（MCP 端点默认 `/mcp`，健康检查默认 `/health`）；容器或网关部署后的前缀与请求体上限（`MCP_MAX_REQUEST_BODY_BYTES`）变更时，请同步核对 `.env.example` 与部署说明。
2. **认证与身份**：已对接 `middleware-service` 平台注册与后台心跳保活（默认平台代号 `mcp-server`，未配置可离线）；`/mcp` 入站请求暂未启用 Bearer Token 拦截，现阶段依赖内网隔离与 `MCP_ALLOWED_HOSTS` / `MCP_ALLOWED_ORIGINS` 白名单保护，后续按需开启统一鉴权；服务端必须从可信会话解析操作者身份，严禁信任客户端直传的操作者标识。
3. **统一错误与脱敏**：错误响应返回结构化业务错误码与面向调用方的安全提示，禁止暴露内部异常堆栈、原始凭据或私有地址。
4. **维护要求**：新增、删除或修改接口后，须同步更新对应资源文档顶部的 `## 接口目录` 与上表；新增业务接口文档请复制 [接口契约编写样板](template.md) 并按小写 kebab-case 命名。
