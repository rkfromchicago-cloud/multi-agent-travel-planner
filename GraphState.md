# GraphState.py — State, Nodes and Flow

This document explains `GraphState.py`: what lives in the state, which node reads or writes each field, and how a request moves through the graph.

---

## 1. Big picture

The app is a **router → parallel workers → synthesizer** LangGraph.

```mermaid
flowchart TD
    START([START]) --> O[orchestrator<br/>classify_query_parallel]
    O -- "dispatch_to_agents<br/>(Send API, parallel)" --> S[search_agent_node]
    O -- "dispatch_to_agents<br/>(Send API, parallel)" --> P[planner_agent_node]

    S -- "last msg has tool_calls" --> ST[search_tool_node]
    ST --> S
    S -- "no tool_calls" --> SY[synthesizer]

    P -- "last msg has tool_calls" --> PT[planner_tool_node]
    PT --> P
    P -- "no tool_calls" --> SY

    SY --> END([END])
```

| Node | Job | LLM? |
|---|---|---|
| `orchestrator` | Decide which agent(s) handle the query and write a sub-query for each | Yes (structured output) |
| `search_agent_node` | Flights / hotels. Decides whether to call `search_flights` or `search_hotels` | Yes (tools bound) |
| `search_tool_node` | Runs the tools the search agent asked for | No |
| `planner_agent_node` | Itinerary, tips, weather, visas. Can call `internet_search` and `call_itinerary_research_agent` | Yes (tools bound) |
| `planner_tool_node` | Runs the tools the planner asked for | No |
| `synthesizer` | Merges the agents' answers into one response | Yes |

---

## 2. The data models

### `AgentTask` (Pydantic, line 15)
One unit of work for one agent.

| Field | Meaning |
|---|---|
| `source` | `"search_agent_node"` or `"planner_agent_node"`. This is the **routing key**: it must match the node name. |
| `user_query` | The focused sub-query for that agent. For example, "Find hotels in London under $200" rather than the whole user message. |
| `focus` | Optional label for what the agent should concentrate on. |

### `ClassificationResult` (Pydantic, line 47)
The **schema the router LLM must return**.

| Field | Meaning |
|---|---|
| `tasks` | List of `AgentTask`. One item means a single agent. Two items means both run in parallel. |
| `requires_synthesis` | `True` when multiple agents are used. |

### `TravelPlannerState` (TypedDict, line 23): the graph state

This is the shared state every node reads and writes.

| Field | Type / reducer | Written by | Read by | Purpose |
|---|---|---|---|---|
| `messages` | `List[AnyMessage]`, **`operator.add`** | `synthesizer` | caller / `dispatch_to_agents` | The final conversation record (the answer as an `AIMessage`). |
| `user_query` | `str`, overwrite | caller; `dispatch_to_agents` (in each worker's copy) | all agents, router, synthesizer | The current user question. Inside a worker it holds that agent's **sub-query**. |
| `tasks` | `List[AgentTask]`, overwrite | `orchestrator` | `dispatch_to_agents` | The router's plan. |
| `requires_synthesis` | `bool`, overwrite | `orchestrator` | (passed along to workers) | Whether more than one agent is involved. |
| `agent_results` | `List[dict]`, **`operator.add`** | both agent nodes | `synthesizer` | Final answers from each agent: `{agent, focus, result}`. |
| `final_answer` | `str`, overwrite | `synthesizer` | caller | The answer shown to the user. |
| `search_messages` | `List[AnyMessage]`, **`operator.add`** | `search_agent_node`, `search_tool_node` | both search nodes | Private ReAct history for the search agent. |
| `planner_messages` | `List[AnyMessage]`, **`operator.add`** | `planner_agent_node`, `planner_tool_node` | both planner nodes | Private ReAct history for the planner agent. |

### Why the reducers (`Annotated[..., operator.add]`) matter

By default, a node's return value **overwrites** a state key. With `operator.add`, the return value is **appended** to the existing list.

This is needed because:
- The search and planner agents run in the **same superstep**, and both write `agent_results`. Without a reducer, one write would clobber the other (LangGraph raises `InvalidUpdateError`).
- The agent/tool loop needs to keep adding messages to the history instead of replacing it.

Because of this, nodes return **only the new items**, never the full list. That is why `search_agent_node` returns `[response]` and not `search_msgs + [response]`.

### Why separate message channels?

Each agent has its own history (`search_messages`, `planner_messages`) so:
- Their tool calls and `ToolMessage`s don't interleave.
- Each agent only sees its own conversation.
- The model API doesn't reject a history where a `tool_call_id` has no matching `ToolMessage`.

### `AgentWorkerState` (line 59)
Defined but **not used** by any node right now. `dispatch_to_agents` sends a full `TravelPlannerState`-shaped dict instead. You can delete it or switch to it.

---

## 3. Step-by-step flow

### Step 1: `classify_query_parallel` (the orchestrator)

```python
structured_llm = router_llm.with_structured_output(ClassificationResult)
result = structured_llm.invoke([...system prompt..., user query])
return {"tasks": result.tasks, "requires_synthesis": result.requires_synthesis}
```

**What `structured_llm` is:** `llm.with_structured_output(ClassificationResult)` wraps the chat model so it **must reply in the shape of `ClassificationResult`**. The return value of `.invoke()` is already a `ClassificationResult` object, not text, so `result.tasks` works directly with no JSON parsing.

The system prompt tells the model:
- Which agents exist and what each one does.
- Routing rules: one agent versus both.
- Few-shot examples of the output.

Example:

| User query | `tasks` | `requires_synthesis` |
|---|---|---|
| "Find flights DEL to DXB" | `[search_agent_node]` | `False` |
| "Plan a 5-day trip to Paris" | `[planner_agent_node]` | `False` |
| "Plan a week in London and find hotels under $200" | `[search_agent_node, planner_agent_node]` | `True` |

### Step 2: `dispatch_to_agents` (fan-out with `Send`)

This is a **routing function** used in `add_conditional_edges`, not a node. It returns a list of `Send(node_name, state)` objects, and LangGraph runs all of them **in parallel**.

1. **Merge duplicates.** If the router produced two tasks for the same agent, their queries are joined. Both would otherwise write to the same `search_messages` channel and corrupt each other's history.
2. **Build a `worker_state`** for each agent. It copies the shared fields, sets `user_query` to the sub-query, and starts `agent_results` and both message lists empty.
3. **Send** it: `Send("search_agent_node", worker_state)`.

### Step 3: Agent nodes (`search_agent_node` / `planner_agent_node`)

Each one:
1. Builds `[SystemMessage(instructions)] + its_own_history`.
2. On the **first call only** (history empty), adds `HumanMessage(user_query)` and **saves it** to the history. Saving it matters: the next loop iteration would otherwise lose the question.
3. Calls the model with tools bound (`llm.bind_tools(...)`).
4. Returns the new messages. If the response has **no `tool_calls`**, it is the final answer and goes into `agent_results`.

### Step 4: Tool nodes (`search_tool_node` / `planner_tool_node`)

They look at the last AI message and run its tool calls through `run_pending_tool_calls` → `run_tool_calls`:
- Each `tool_call` gets **exactly one** `ToolMessage` with the same `tool_call_id`.
- Unknown tools and exceptions become an error string, not a crash. OpenAI rejects the next request if any `tool_call_id` has no reply, so this keeps the loop alive.
- `run_pending_tool_calls` only answers calls that don't already have a `ToolMessage`.

These are custom nodes rather than `langgraph.prebuilt.ToolNode` because they must read and write `search_messages` / `planner_messages` instead of `messages`.

### Step 5: Loop control (`should_continue_for_*`)

After each agent node:
- Last message has `tool_calls` → go to the tool node, which then goes back to the agent node.
- Otherwise → go to `synthesizer`.

### Step 6: `synthesizer_node`

| Situation | Behaviour |
|---|---|
| No `agent_results` | "I couldn't process your request." |
| One result | Returned as-is, with no extra LLM call |
| Several results | One LLM call merges them into a single organised answer |

It writes `final_answer` and appends an `AIMessage` to `messages`.

### Step 7: Graph assembly (`build_parallel_travel_agent`)
- `InMemorySaver` is the checkpointer, so state is saved per `thread_id`.
- `agent = build_parallel_travel_agent()` is compiled at import time.

---

## 4. Worked example

Query: *"Plan a week in London and find hotels under $200/night"*

1. `orchestrator` returns two tasks and `requires_synthesis=True`.
2. `dispatch_to_agents` sends two workers in parallel.
3. **Search branch:** `search_agent_node` calls `search_hotels` → `search_tool_node` returns hotel JSON → `search_agent_node` writes a summary. No tool calls, so it appends to `agent_results`.
4. **Planner branch:** `planner_agent_node` calls `internet_search` → `planner_tool_node` runs it → `planner_agent_node` writes the itinerary and appends to `agent_results`.
5. `synthesizer` sees two entries in `agent_results`, merges them, and sets `final_answer`.

---

## 5. Things to watch (found while reading the code)

1. **Synthesizer may run more than once.** The two branches finish after different numbers of steps (the search loop and the planner loop have different lengths). A node runs as soon as an incoming edge fires, so `synthesizer` can run once with only the faster agent's result, then again when the slower one finishes. To wait for both, use a join, e.g. `builder.add_edge(["search_agent_node", "planner_agent_node"], "synthesizer")` (note this requires both branches to run), or have the synthesizer return early until the expected number of results is present.
2. **State accumulates across turns on the same `thread_id`.** `agent_results`, `search_messages` and `planner_messages` use `operator.add` and are checkpointed. In the `__main__` demo, turn 2 and turn 3 still carry turn 1's results and history, so the synthesizer may see stale results and the agents see old messages. Resetting these needs a different reducer (e.g. a custom one that accepts a "clear" signal), or a fresh `thread_id` per question.
3. **`AgentWorkerState` is unused.** Remove it or use it as the `Send` payload type.
4. **`requires_synthesis` is stored but never read to choose a path.** The synthesizer decides on `len(agent_results)` instead. That is fine, but the flag is effectively informational.
5. ~~Circular import risk.~~ **Fixed:** `llm`, `internet_search` and the SerpApi tools now live in `utility/shared.py`. `main.py` is only a smoke test that nothing imports.
6. **Duplicate import.** `Literal` is imported twice (lines 1 and 359).
