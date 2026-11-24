# 精确日历计算通用工具（`calculate_date`）

本文件描述 `知识沉淀MCP Server` 第 1 梯队通用工具 `calculate_date` 的用途边界、日历运算顺序、参数与输出契约及纠错渲染规则。

---

## 1. 用途与适用范围

- **使用者与目标**：供各业务应用的 Agent 或 MCP 客户端在已知起算时间的前提下，执行精准公历加减计算（支持正负年、月、日、时、分、秒偏移，如合同到期日、回溯窗口、跨闰年/月末账期推算）。
- **与 `get_current_time` 的边界**：当需要先取得当前时刻作为起算点时，调用方应先调用 [当前时间查询通用工具](current-time-tool.md)，再将结果传入 `calculate_date` 的 `start_time`；本工具本身只执行确定性日历计算，不读取系统时钟。

---

## 2. 业务输入与输出契约

- **工具注解（MCP `ToolAnnotations`）**：`read_only_hint=True`、`destructive_hint=False`、`idempotent_hint=True`、`open_world_hint=False`。
- **单一状态元数据（MCP `meta`）**：`{"progress": {"type": "thinking", "message": "正在思考"}}`。
- **输入参数（`DateCalculateArguments`，`extra="forbid"`，`strict=True`）**：
  - `start_time`（`StrictStr`，必填）：支持 `YYYY-MM-DD` 或 `YYYY-MM-DD[T ]HH:MM:SS[.ffffff][Z|±HH:MM]`；省略时区时默认按北京时间（`UTC+08:00`）解析；偏移量小时须在 `00..23`、分钟须在 `00..59`。
  - `years`、`months`、`days`、`hours`、`minutes`、`seconds`（`StrictInt | None = None`，可选）：支持正数、负数与 `0`（严格拒绝布尔值与浮点数）。
- **成功结构化结果（`DateCalculateResult`）**：

```json
{
  "start_time": "2024-02-29T10:00:00+08:00",
  "result_time": "2025-02-28T10:00:00+08:00",
  "weekday": "星期五",
  "month_end_clamped": true
}
```

- **失败结构化结果（`DateCalculateError`，`is_error=True`）**：返回 `{"error", "reason", "required_action"}`，仅含脱敏后的中文纠错说明。

---

## 3. 精确日历运算顺序与关键设计决策

```mermaid
flowchart LR
    A[校验 start_time 与偏移量] --> B[合并计算目标 month_index]
    B --> C[检查公历年份 1..9999 边界]
    C --> D[先执行月末日期截断并记录 month_end_clamped]
    D --> E[再叠加 days/hours/minutes/seconds timedelta]
    E --> F[渲染结构化结果与可读正文]
```

1. **先年月、后月末截断、再时间差**：通过 `month_index = (start.year - 1) * 12 + start.month - 1 + years * 12 + months` 一次算出目标年月并校验年份落在 `1..9999` 之间；随后将日期截断至 `min(start.day, calendar.monthrange(year, month)[1])` 并记录 `month_end_clamped = (clamped_day != start.day)`，最后再应用 `timedelta(days=..., hours=..., minutes=..., seconds=...)`，与参考实现保持完全一致。
2. **输入时区原样保留**：若 `start_time` 显式携带 `Z` 或 `±HH:MM`，计算与输出均沿用原有时区偏移；仅无时区输入补全为 `UTC+08:00`。
3. **脱敏就近纠错**：非法 `start_time`（如 `2025-02-29`、非法偏移 `+25:00`、越界年份）由 `_build_start_time_validation_error` 或服务层捕获并转化为中文纠错指引，不回显原始堆栈或 Pydantic 内部 URL。

---

## 4. 权限、例外与失败处置

- **可见与操作权限**：纯只读无状态通用工具，不读写业务私有库或外部网络。
- **失败边界**：越界年份（`< 1` 或 `> 9999`）、非法日期字符串、非严格整数偏移量以及 `extra="forbid"` 未定义字段均受控返回失败状态，并明确告知调用方如何修正入参。

---

## 5. 依赖、配置与验收关联

- **关联接口**：[MCP Streamable HTTP 统一端点](../../api/mcp-server.md#mcp-streamable-http-统一端点)
- **源码实现**：`app/schema/date_calculator.py`、`app/service/date_calculator_service.py`、`app/tool/date_calculator.py`
- **自动化验证**：`tests/test_tier1_calculate_date.py`、`tests/e2e/test_tier1_features.py`、`tests/e2e/test_tier2_boundaries.py`
