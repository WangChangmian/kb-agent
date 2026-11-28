# kb-agent · 员工手册与年假查询 Agent

基于 FastAPI、LangChain 和 DeepSeek 的企业知识库实习作品。项目使用虚构员工手册和模拟员工数据，演示同一个问题如何同时查询制度和员工余额，例如「E1001 还剩几天年假，申请要提前几天？」

- **知识库问答**按章节切分 Markdown，向量召回后用 cross-encoder 精排。达到相关度阈值的片段进入模型，回答通过 SSE 流式返回并附原文片段。
- **Agent 问答**通过 Function Calling 选择年假余额和知识库工具。演示页支持连续追问，可展开查看工具名、执行状态和耗时。
- **评估**分别检查知识证据、规则判卷、无资料时的行为，以及 Agent 工具选择和多轮任务结果。逐例 JSON 报告支持比较模型、检索参数与向量库配置。

## 快速开始

使用 Python 3.12 或 3.13。在项目根目录安装依赖并复制配置模板。Windows PowerShell 示例：

```powershell
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

在新建的配置中填入 DeepSeek 的 `LLM_API_KEY` 和硅基流动的 `EMBEDDING_API_KEY`。模板使用 Chroma 本地持久化、`deepseek-v4-flash` 和硅基流动的 bge-m3。精排与向量服务共用硅基流动凭证。已配置 Milvus 的环境可先启动 Milvus，或在 PowerShell 执行 `$env:VECTOR_BACKEND = "chroma"` 临时切到 Chroma。

```powershell
python scripts/seed.py
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

打开 [演示页](http://127.0.0.1:8000/static/demo.html)，用「Agent 工具调用」模式发送混合问题，接着问「他已经休了几天？」。在「知识库检索」模式发送「年假满一年可以休几天？」可以查看原文片段。

建议对新库执行一次入库。入库脚本按**内容哈希当 id**，重复执行只会覆盖、不会产生重复块（幂等）；从旧版升级时建议先删除/清空旧集合再入库（旧块是随机 id，Milvus 集合也可能按 `auto_id` 创建，与新 id 对不上）。注意：**文档内容更新后重新入库，旧版本的块会残留**（哈希 id 只覆盖"同内容"，不清理"旧版本"）——需要先删对应的旧块或整库重建再入库。更换向量模型时请使用重新构建的索引。需要运行 Milvus 或容器时，参见 [部署指南](docs/deployment.md)。

## 工作流程

```mermaid
flowchart LR
    D["员工手册与客服资料"] --> I["分块和向量化"] --> V[("Chroma / Milvus")]
    UI["演示页"] --> RAG["流式知识库问答"]
    UI --> A["Agent 对话"]
    A --> E["模拟员工年假工具"]
    A --> R["知识库工具"]
    RAG --> R
    R --> V
    R --> X["Cross-encoder 精排"]
    X --> L["对话模型"]
    A --> L
```

检索成功但没有达标证据时，流式接口直接回复资料中未找到相关内容。向量库或精排故障会发出错误事件。Agent 每轮最多请求模型 4 次、执行 8 次工具，连续两次工具失败时结束本轮。会话按请求串行执行，保留最近 4 个成功问答回合。员工查询的历史回答以工号和姓名摘要写入，方便追问时查询当前数据。

## 运行测试与评估

```powershell
python -m pytest --basetemp=.pytest_cache/kb-agent-run -q
python -m eval.run_eval --all --output eval-report.json
```

测试覆盖工具回填、失败回合后的恢复、会话隔离、Chroma 入库检索、SSE 错误协议和评估口径，在本地替身下运行，无需外部 API 凭证。在线评估使用已配置的外部服务。当前评估集含 **22 道 RAG 题**和 **5 个 Agent 任务**，设计与结果见 [评估报告](docs/evaluation.md)。

## 文档

- [接口与错误约定](docs/api.md)
- [系统架构](docs/architecture.md)
- [面试讲稿](docs/interview_script.md)

员工数据是内存中的演示样例。默认服务只绑定本机，公共部署需要接入身份和授权，并限制访问频率。当前会话也保存在应用进程内，多实例部署需要共享会话存储。
