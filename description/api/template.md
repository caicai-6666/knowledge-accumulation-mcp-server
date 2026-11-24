# <业务资源名称> API（复制后改名）

> **使用说明：** 复制本样板到 `description/api/<resource-name>.md`，删除本提示并按实际接口填写。每个接口使用独立的二级标题（`##`），并同步更新顶部 `## 接口目录` 与 [API 接口总览](readme.md)。

本文件描述 `<业务资源名称>` 相关的外部接口契约，基础路径为 `<API前缀>`。

## 接口目录

| 接口 | 方法 | 完整路径 |
| --- | --- | --- |
| [示例接口名称](#示例接口名称) | `POST` | `<API前缀>/example/{resource_id}` |

---

## 示例接口名称

- **方法与完整路径**：`POST <API前缀>/example/{resource_id}`
- **接口用途**：说明该接口完成的单一业务动作与适用前提。

### 认证与授权

- **认证方式**：`<例如：Authorization: Bearer <token>>`
- **权限范围**：说明允许调用的角色及资源所有权校验规则。

### 请求参数

- **Path 参数**：
  - `resource_id`（`string`，必填）：资源唯一标识。
- **Query 参数**：无。
- **Header 参数**：
  - `Idempotency-Key`（`string`，可选/必填）：用于写操作防重的幂等键。
- **Body 参数（`application/json`）**：（若无请求体，明确写出“无请求体”）

| 字段 | 类型 | 必填 | 默认值 | 约束与业务含义 |
| --- | --- | --- | --- | --- |
| `name` | `string` | 是 | 无 | 长度 `1..128`，不允许纯空白 |

### 成功响应

- **状态码**：`200 OK`（或 `201 Created`）
- **媒体类型**：`application/json`

```json
{
  "resource_id": "res_0001",
  "status": "active",
  "updated_at": "2026-01-01T00:00:00Z"
}
```

### 错误响应

| 场景 | HTTP 状态码 | 业务错误码 | 调用方处理动作 |
| --- | --- | --- | --- |
| 参数校验失败 | `400` / `422` | `INVALID_ARGUMENT` | 按字段提示修正入参后重试 |
| 未认证或令牌失效 | `401` | `UNAUTHORIZED` | 重新获取有效凭据 |
| 无权访问或资源不可见 | `403` / `404` | `FORBIDDEN` / `NOT_FOUND` | 提示无权限或资源不存在，不泄露他方数据 |
| 重复提交或版本冲突 | `409` | `CONFLICT` | 按原幂等键或最新版本号查询当前状态 |
| 上游依赖超时或送达不明 | `502` / `504` | `UPSTREAM_TIMEOUT` | 携带原关联 ID 对账确认，不盲目重放副作用 |

### 请求示例

```bash
curl -X POST "http://127.0.0.1:<服务端口><API前缀>/example/res_0001" \
  -H "Authorization: Bearer <ACCESS_TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{"name": "示例名称"}'
```

### 行为与边界

- 说明分页、排序、幂等窗口、并发控制、事务提交点及尚未实现的功能边界。
- 关联文档：[数据契约样板](../architecture/data/template.md) | [通用验收清单](../standard/acceptance.md)。
