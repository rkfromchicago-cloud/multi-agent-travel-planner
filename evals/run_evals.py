"""Offline evaluation + online judging.

  python -m evals.dataset                      # create the golden dataset (once)
  python -m evals.run_evals                    # run the app on the dataset, score with the judges
  python -m evals.run_evals --prefix gpt4o-mini-v2 --concurrency 2
  python -m evals.run_evals --online --limit 20   # judge recent production traces, attach feedback

NOTE: offline runs call OpenAI, Tavily and SerpApi for real (costs money).
"""
import argparse
import uuid

from langchain_core.messages import ToolMessage
from langsmith import Client, evaluate

from evals.dataset import DATASET_NAME
from utility.observability import require_langsmith
from evals.judges import EVALUATORS, relevance, groundedness


def _evidence(values: dict, max_chars: int = 12000) -> str:
    """Raw tool results from both agents - what the answer must be grounded in."""
    parts = []
    for m in values.get("search_messages", []) + values.get("planner_messages", []):
        if isinstance(m, ToolMessage):
            parts.append(f"[{m.name}] {str(m.content)[:3000]}")
    return "\n".join(parts)[:max_chars]


def target(inputs: dict) -> dict:
    """The system under test: one fresh conversation per example."""
    from GraphState import agent
    from utility.observability import build_run_config
    thread = f"eval-{uuid.uuid4().hex[:8]}"
    config = build_run_config(thread, run_name="eval-turn", extra_tags=["eval"])
    config.pop("run_id")  # evaluate() assigns its own run id
    values = agent.invoke({
        "user_query": inputs["query"], "messages": [], "tasks": [], "requires_synthesis": False,
        "agent_results": [], "final_answer": "", "search_messages": [], "planner_messages": [],
    }, config=config)
    return {
        "answer": values.get("final_answer", ""),
        "agents": sorted({t.source for t in values.get("tasks", [])}),
        "evidence": _evidence(values),
    }


def run_offline(prefix: str, concurrency: int):
    res = evaluate(
        target, data=DATASET_NAME, evaluators=EVALUATORS,
        experiment_prefix=prefix, max_concurrency=concurrency,
        metadata={"judge_model": __import__("os").getenv("JUDGE_MODEL", "gpt-4o")},
    )
    print(res)


def run_online(limit: int):
    """Reference-free judging of real traffic: scores land on the trace as feedback."""
    import os
    client = Client()
    project = os.getenv("LANGSMITH_PROJECT", "travel-planner")
    runs = client.list_runs(project_name=project, is_root=True, limit=limit,
                            filter='and(eq(name, "travel-planner-turn"), has(tags, "streamlit"))')
    n = 0
    for r in runs:
        out = r.outputs or {}
        answer, query = out.get("final_answer"), (r.inputs or {}).get("user_query")
        if not answer or not query:
            continue
        # Only relevance is meaningful online: the root run has no tool evidence for groundedness.
        res = relevance({"query": query}, {"answer": answer})
        client.create_feedback(run_id=r.id, key=res["key"], score=res["score"],
                               comment=res["comment"], source_info={"judge": "llm"})
        n += 1
    print(f"Judged {n} production traces.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--prefix", default="travel-planner")
    ap.add_argument("--concurrency", type=int, default=2)
    ap.add_argument("--online", action="store_true")
    ap.add_argument("--limit", type=int, default=20)
    a = ap.parse_args()
    require_langsmith()
    run_online(a.limit) if a.online else run_offline(a.prefix, a.concurrency)
