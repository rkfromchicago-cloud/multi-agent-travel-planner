# Multi-Agent Travel Planner

A multi-agent travel assistant built with **LangGraph** and **LangChain**. An orchestrator reads the
user's request, splits it into sub-tasks, runs specialist agents **in parallel**, and merges their
answers into one response.

- **Search agent** - live flight and hotel search (Google Flights / Google Hotels via SerpApi)
- **Planner agent** - travel guidance (weather, visas, best season, tips) and day-by-day itineraries
- **Deep research agent** - a `deepagents` agent that researches and writes detailed itineraries
- **Orchestrator + synthesizer** - routes the query, then combines the results

---

## Architecture

```
                       +--------------+
        user query --> | orchestrator |  (LLM with structured output -> list of tasks)
                       +------+-------+
                              | Send API (parallel fan-out)
              +---------------+----------------+
              v                                v
     +-------------------+           +--------------------+
     | search_agent_node | <-loop->  | planner_agent_node | <-loop->
     +---------+---------+           +---------+----------+
               |  search_tool_node             |  planner_tool_node
               |  (flights, hotels)            |  (Tavily, itinerary agent)
               v                                v
                       +--------------+
                       | synthesizer  |  merges agent_results
                       +------+-------+
                              v
                        final_answer
```

1. `orchestrator` (`classify_query_parallel`) asks the LLM for a list of `AgentTask`s and a
   `requires_synthesis` flag.
2. `dispatch_to_agents` fans the tasks out with LangGraph's `Send` API. Tasks for the same agent are
   merged into one worker, because the message channels are shared.
3. Each agent loops between its model node and its tool node until the model stops calling tools.
4. `synthesizer` returns the single result as-is, or asks the LLM to combine several.
5. The graph is compiled with `InMemorySaver`, so calls that share a `thread_id` keep their
   conversation state.

---

## Project structure

| File | Purpose |
|------|---------|
| `utility/shared.py` | Shared setup: loads `.env`, creates the `llm` (`ChatOpenAI`), the Tavily `internet_search` tool, and the SerpApi tools `search_flights` and `search_hotels`. |
| `main.py` | Smoke test for `utility/shared.py` (LLM + Tavily). Nothing imports it. |
| `agents/FlightHotelSearchAgent.py` | System prompt for the search agent and a standalone `create_agent` demo. Exports `search_tools` and `flightHotelSearch_instructions`. |
| `agents/TravelScoutAgent.py` | System prompt for the planner/scout agent, the `call_itinerary_research_agent` tool, and a standalone demo. |
| `agents/DeepResearchAgent.py` | The `deepagents`-based `itinerary_research_agent`. Also saves its graph to `graph.png`. |
| `app.py` | **Streamlit UI**: a chat window plus a dashboard with flights, hotels, photos and sources. |
| `GraphState.py` | **The agent graph.** Defines the state, the orchestrator, the parallel agents, the synthesizer, and runs a demo conversation. |
| `requirements.txt` | Python dependencies. |

> Demo code in every module sits under `if __name__ == "__main__":`, so importing a module
> (as `app.py` does) makes no API calls.

---

## Requirements

- Python **3.12** (the project was developed on 3.12)
- API keys:
  - **OpenAI** - the LLM (https://platform.openai.com)
  - **Tavily** - web search (https://tavily.com)
  - **SerpApi** - flight and hotel search (https://serpapi.com)
- Internet access. The graph image uses the mermaid.ink web service.

### Python libraries

See `requirements.txt`. Key packages:

| Package | Used for |
|---------|----------|
| `langgraph` | State graph, `Send` parallelism, `InMemorySaver` checkpointing |
| `langchain` | `create_agent`, messages, `init_chat_model` |
| `langchain-openai` | `ChatOpenAI` |
| `langchain-tavily` | `TavilySearch` tool |
| `deepagents` | `create_deep_agent` for the itinerary research agent |
| `google-search-results` | SerpApi client (`from serpapi import GoogleSearch`) |
| `pydantic` | Tool input schemas and structured output |
| `python-dotenv` | Loading `.env` |

---

## Setup

```bash
# 1. Create and activate a virtual environment
python3.12 -m venv .venv
source .venv/bin/activate

# 2. Install dependencies
pip install --upgrade pip
pip install -r requirements.txt
```

### Configure environment variables

Create a `.env` file in the project root:

```env
OPENAI_API_KEY=sk-...
OPENAI_CHAT_MODEL=gpt-4o-mini      # optional, this is the default
TAVILY_API_KEY=tvly-...
SERPAPI_API_KEY=...                # `SERP_API_KEY` is also accepted
```

> Never commit `.env`. Add it to `.gitignore`.

---

## Running

### Web UI (recommended)

```bash
streamlit run app.py
```

Opens http://localhost:8501 with two views in the sidebar:

- **💬 Chat** - type a prompt and watch live progress (routing, searching, researching,
  combining) while the answer is written. Example prompts are in the sidebar; **New chat** resets.
- **📊 Dashboard** - pick any question from the session to see:
  - metrics (flights / hotels / photos / sources found)
  - **Overview** - the full answer and how the request was routed
  - **Flights** - cards with airline logo, duration, stops, legs and price
  - **Hotels** - cards with photo, stars, nightly price and rating
  - **Gallery** - destination photos from web research
  - **Sources** - links to the pages used

Flight and hotel searches need future `YYYY-MM-DD` dates in the prompt. Photos and sources appear
whenever the agents did web research (itineraries, travel questions).

### Command line

Run the full multi-agent graph:

```bash
python GraphState.py
```

This runs a three-turn conversation about Jaipur with a shared `thread_id`, printing each
`final_answer`:

1. "What is the best time to visit Jaipur?"
2. "Major historical sites there (must visit kind of)"
3. "What all cities I can cover along with this tour ..."

Run an individual agent on its own:

```bash
python -m agents.FlightHotelSearchAgent # flight and hotel search demo
python -m agents.TravelScoutAgent  # travel scout demo
python -m agents.DeepResearchAgent # itinerary agent; writes graph.png and opens it (macOS)
python main.py                     # smoke test: LLM + Tavily
```

### Using your own query

```python
from GraphState import agent

config = {"configurable": {"thread_id": "my-session"}}
result = agent.invoke(
    {
        "user_query": "Find flights JFK to LHR on 2027-01-21 (1 adult, one way) and plan 3 days in London",
        "messages": [], "tasks": [], "requires_synthesis": False,
        "agent_results": [], "final_answer": "",
        "search_messages": [], "planner_messages": [],
    },
    config=config,
)
print(result["final_answer"])
```

Use dates in the future. Flight and hotel searches return nothing for past dates.

### Example queries

| Query | Routed to |
|-------|-----------|
| "Find flights from DEL to DXB" | search agent only |
| "Plan a 5-day trip to Paris" | planner agent only |
| "Plan a week in London and find hotels under $200/night" | both agents, then synthesis |

---

## Troubleshooting

| Symptom | Cause / fix |
|---------|-------------|
| `ImportError: cannot import name 'GoogleSearch' from 'serpapi'` | The wrong package is installed. Run `pip uninstall serpapi` and then `pip install google-search-results`. |
| `ERROR: No matching distribution found for install` | Typo in the pip command. Use `pip install --upgrade pip`, then a separate `pip install ...`. |
| `<IPython.core.display.Image object>` printed | `display()` only renders in notebooks. Save the PNG and open it, as `DeepResearchAgent.py` does. |
| OpenAI 400: `An assistant message with 'tool_calls' must be followed by tool messages` | Every tool call needs a `ToolMessage` reply. The tool nodes use `run_pending_tool_calls` for this. Duplicate tasks are merged in `dispatch_to_agents`. |
| Flights or hotels return an error or nothing | Check `SERPAPI_API_KEY`, and use future dates and valid IATA airport codes. |
| Dashboard shows 0 photos | The agents answered without web research. Ask about a destination or itinerary. |

---

## Known issues and next steps

- The Tavily capture buffer behind the dashboard photos is a process-wide list. It is fine for local
  use, but concurrent users would mix photos. Key it by session before deploying.
- The orchestrator routes on the latest message only, so follow-ups such as "hotels there" don't
  see earlier turns. Pass recent chat history to it for true multi-turn context.
- `InMemorySaver` loses state when the process exits. Use a persistent checkpointer (SQLite or
  Postgres) for real sessions.
