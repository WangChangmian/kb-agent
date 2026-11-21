# API 文档

默认服务地址为 `http://127.0.0.1:8000`。交互文档位于 `/docs`，双模式演示位于 `/static/demo.html`。两个聊天接口均校验去掉首尾空白后的问题长度为 1 至 2000 个字符。

## POST /chat/stream

提交 JSON，例如 `{"question":"年假满一年可以休几天？"}`。响应是 SSE 流，每条事件以两个换行结束。前端使用 `fetch` 和 `ReadableStream` 读取带请求体的 POST。

```text
data: {"type":"token","content":"入职满一年每年享有 5 天年假。"}

data: {"type":"sources","sources":[{"source":"星辰科技员工手册.md","section":"年假制度","content":"正式员工入职满 1 年后……","score":0.612}]}
```

- `token` 是回答片段。回答完成后发送 `sources`，分数来自精排，纯文本块的 `section` 可以为 null。
- 证据不足时发送固定的未找到提示及空 `sources` 数组。
- 依赖失败时发送 `error` 终止事件，含 `code` 和 `content`。检索失败为 `retrieval_error`，生成中断为 `generation_error`。客户端应按终止事件判断结果。
- 响应头 `X-Request-ID` 可用于定位服务日志。

## POST /agent/chat

首次请求示例：

```json
{
  "question": "E1001 还剩几天年假？",
  "include_trace": true
}
```

返回 `answer`、`session_id`、`request_id` 和 `status`。设置 `include_trace: true` 会附带模型调用步数、总耗时和各工具的步骤、名称、结果状态、耗时。第二轮原样传回 `session_id`，例如继续问「他已经休了几天？」。

- 省略会话标识时，服务分配独立的随机标识。也接受长度为 1 至 64 的字母、数字、下划线和连字符组合，用于旧客户端。
- 状态 `completed` 表示模型给出了回复。`tool_failure`、`step_limit` 和 `tool_limit` 提示本轮提前结束，失败回合不会写入跨轮记忆。
- 模型异常返回 HTTP 502（`model_error`）。工具依赖不可用或所有会话槽都在忙时返回 HTTP 503。输入校验失败返回 HTTP 422。
- 会话保存在当前进程，超出会话容量时淘汰最久未访问的空闲会话。重启应用后会话历史清空。
- 追问可以沿用前轮的员工工号和姓名。成功查询后的会话历史用员工标识摘要代替回答文本，提示模型再次查询当前数值。

## GET /health

返回 `{"status":"ok"}`，用于检查应用进程存活。模型供应商和向量库的可用性由聊天接口的响应反映。
