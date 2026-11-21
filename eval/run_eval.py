"""在线评估，输出逐例结果与可比较的 JSON 报告。"""
import argparse
from collections import defaultdict
import hashlib
import json
import math
from pathlib import Path
import sys
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import settings
from eval.judge import check_answer
from services.agent import AgentSession
from services.retriever import NO_EVIDENCE, answer_from_documents, retrieve


def _load(name):
    data = Path(__file__).with_name(name).read_bytes()
    return json.loads(data), hashlib.sha256(data).hexdigest()


def _rag_case(item, k):
    started = perf_counter()
    docs = retrieve(item["question"], k=k)
    retrieval_ms = round((perf_counter() - started) * 1000, 2)
    sections = {doc.metadata.get("section") for doc in docs}
    expected = set(item.get("sections", [item["section"]] if "section" in item else []))
    unanswerable = item["not_found"]
    if unanswerable:
        checks = {"retrieval_abstention": not docs}
    else:
        checks = {"evidence_hit": expected.issubset(sections)}

    error = None
    try:
        answer = answer_from_documents(item["question"], docs)
    except Exception as exc:
        answer = ""
        error = f"generation:{type(exc).__name__}"
    if unanswerable:
        checks["rule_answer_match"] = check_answer(answer, "", not_found=True)
        checks["grounded_abstention"] = answer == NO_EVIDENCE and not docs
    else:
        hints = item.get("answer_hints") or [item["answer_hint"]]
        checks["rule_answer_match"] = all(check_answer(answer, hint) for hint in hints)
    return {
        "checks": checks,
        **({"error": error} if error else {}),
        "answer": answer,
        "expected": item,
        "retrieval_ms": retrieval_ms,
        "evidence": [{
            "section": doc.metadata.get("section"),
            "score": doc.metadata.get("rerank_score"),
        } for doc in docs],
    }


def _agent_case(item):
    session = AgentSession()
    turns = []
    error = None
    for turn in item["turns"]:
        result = session.run(turn["question"])
        if result.status == "model_error":
            error = "model_error"
        elif any(call.status == "unavailable" for call in result.tools):
            error = "tool_unavailable"
        tools = [call.name for call in result.tools if call.status == "ok"]
        turns.append({
            "question": turn["question"],
            "answer": result.answer,
            "status": result.status,
            "steps": result.steps,
            "expected_tools": turn["tools"],
            "expected_answer_hints": turn["answer_hints"],
            "tool_trace": [vars(call) for call in result.tools],
            "tools_ok": sorted(set(tools)) == sorted(turn["tools"])
            and len(tools) == len(result.tools),
            "answer_ok": all(check_answer(result.answer, hint) for hint in turn["answer_hints"]),
        })
    return {
        **({"error": error} if error else {}),
        "checks": {
            "tool_routing": all(turn["tools_ok"] for turn in turns),
            "task_success": all(turn["status"] == "completed" and turn["tools_ok"]
                                and turn["answer_ok"] for turn in turns),
        },
        "turns": turns,
    }


def _summarize(rows):
    grouped = defaultdict(list)
    for row in rows:
        for name, passed in row["checks"].items():
            grouped[name].append(passed)
    durations = sorted(row["duration_ms"] for row in rows)
    return {
        "cases": len(rows),
        "errors": sum("error" in row for row in rows),
        "latency_ms": {
            f"p{percentile}": durations[math.ceil(len(durations) * percentile / 100) - 1]
            for percentile in (50, 95) if durations
        },
        "checks": {
            name: {"passed": sum(values), "total": len(values)}
            for name, values in grouped.items()
        },
    }


def _run_suite(dataset, evaluate, core_checks):
    rows = []
    for index, item in enumerate(dataset, start=1):
        label = item.get("id") or item["question"]
        started = perf_counter()
        try:
            details = evaluate(item)
        except Exception as exc:
            checks = core_checks(item)
            details = {"checks": dict.fromkeys(checks, False), "error": type(exc).__name__}
        row = {"case": index, "label": label, **details,
               "duration_ms": round((perf_counter() - started) * 1000, 2)}
        rows.append(row)
        failed = ", ".join(name for name, passed in row["checks"].items() if not passed)
        mark = row.get("error") or failed or "PASS"
        print(f"[{mark}] {label} ({row['duration_ms']:.0f} ms)")
    return {"summary": _summarize(rows), "cases": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--basic", action="store_true", help="只跑 RAG 评估（默认）")
    mode.add_argument("--agent", action="store_true", help="只跑 Agent 任务评估")
    mode.add_argument("--all", action="store_true", help="运行 RAG 和 Agent 评估")
    mode.add_argument("--show", action="store_true", help="只打印检索结果")
    parser.add_argument("--limit", type=int, help="仅运行每套数据前 N 例")
    parser.add_argument("--output", type=Path, help="将逐例结果保存为 JSON")
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit 必须大于零")

    report = {
        "config": {
            "model": settings.llm_model,
            "embedding": settings.embedding_model,
            "reranker": settings.rerank_model,
            "vector_backend": settings.vector_backend,
            "recall_k": settings.retriever_recall_k,
            "top_k": settings.retriever_top_k,
            "embedding_threshold": settings.retriever_score_threshold,
            "rerank_threshold": settings.rerank_score_threshold,
        },
        "suites": {},
    }
    if not args.agent:
        dataset, version = _load("eval_set.json")
        if args.show:
            for item in dataset[:args.limit]:
                print(item["question"])
                for doc in retrieve(item["question"]):
                    print(f"  {doc.metadata.get('section')} {doc.metadata.get('rerank_score'):.4f}"
                          f" {doc.page_content[:60]}")
            return 0
        report["suites"]["rag"] = _run_suite(
            dataset[:args.limit], lambda item: _rag_case(item, settings.retriever_top_k),
            lambda item: ("rule_answer_match", "retrieval_abstention", "grounded_abstention")
            if item["not_found"] else ("rule_answer_match", "evidence_hit"),
        )
        report["suites"]["rag"]["dataset_sha256"] = version
    if args.agent or args.all:
        dataset, version = _load("agent_eval_set.json")
        report["suites"]["agent"] = _run_suite(
            dataset[:args.limit], _agent_case, lambda _: ("tool_routing", "task_success"),
        )
        report["suites"]["agent"]["dataset_sha256"] = version

    for suite, result in report["suites"].items():
        print(f"\n{suite}: {json.dumps(result['summary'], ensure_ascii=False)}")
    if args.output:
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                               encoding="utf-8")
    return int(any(result["summary"]["errors"] for result in report["suites"].values()))


if __name__ == "__main__":
    raise SystemExit(main())
