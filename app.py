"""Streamlit UI for the multi-agent travel planner.

Run with:  streamlit run app.py

Two pages (sidebar):
  * Chat       - type a prompt, watch the agents work, read the answer.
  * Dashboard  - flights, hotels, photo gallery and sources for any past chat turn.
"""
import json
import uuid

import streamlit as st

st.set_page_config(page_title="Travel Planner", page_icon="✈️", layout="wide")

EXAMPLES = [
    "What is the best time to visit Jaipur?",
    "Plan a 3-day itinerary for Rome for a food and history lover",
    "Find flights from JFK to LHR on 2027-03-10 for 1 adult, one way",
    "Find hotels in Paris from 2027-04-01 to 2027-04-04 for 2 adults",
]

NODE_LABELS = {
    "orchestrator": "🧭 Routing your request",
    "search_agent_node": "🔎 Search agent thinking",
    "search_tool_node": "✈️ Searching flights / hotels",
    "planner_agent_node": "🗺️ Planner agent thinking",
    "planner_tool_node": "🌐 Researching the web",
    "synthesizer": "🧩 Combining results",
}


# --------------------------------------------------------------------------- #
# Agent + data helpers
# --------------------------------------------------------------------------- #
@st.cache_resource(show_spinner="Starting agents...")
def get_agent():
    from GraphState import agent  # imported lazily so the page renders first
    return agent


def _loads(content):
    try:
        return json.loads(content) if isinstance(content, str) else content
    except (TypeError, ValueError):
        return None


def _add_tavily(payload, data, seen_img, seen_src):
    for img in payload.get("images") or []:
        url = img.get("url") if isinstance(img, dict) else img
        if url and url not in seen_img:
            seen_img.add(url)
            data["images"].append(
                {"url": url, "caption": (img.get("description") or "") if isinstance(img, dict) else ""})
    for r in payload.get("results") or []:
        url = r.get("url")
        if url and url not in seen_src:
            seen_src.add(url)
            data["sources"].append({
                "title": ((r.get("title") or "").strip().split("\n")[0][:90]) or url,
                "url": url,
                "snippet": (r.get("content") or "")[:220],
            })


def extract_dashboard_data(search_msgs, planner_msgs, tavily_payloads=()):
    """Turn raw tool outputs from ONE chat turn into dashboard-friendly data."""
    data = {"flights": [], "hotels": [], "images": [], "sources": [], "notes": []}
    seen_img, seen_src = set(), set()

    for m in list(search_msgs) + list(planner_msgs):
        if getattr(m, "type", "") != "tool":
            continue
        payload = _loads(m.content)
        name = getattr(m, "name", "") or ""

        if name == "search_flights":
            if isinstance(payload, list):
                data["flights"].extend(payload)
            elif isinstance(payload, dict):
                data["notes"].append(payload.get("error") or payload.get("message") or "")
        elif name == "search_hotels":
            if isinstance(payload, list):
                data["hotels"].extend(payload)
            elif isinstance(payload, dict):
                data["notes"].append(payload.get("error") or payload.get("message") or "")
        elif isinstance(payload, dict) and ("results" in payload or "images" in payload):
            _add_tavily(payload, data, seen_img, seen_src)
    for payload in tavily_payloads:
        _add_tavily(payload, data, seen_img, seen_src)
    return data


def run_turn(prompt: str):
    """Run one user turn, streaming progress into a status box. Returns a run dict."""
    agent = get_agent()
    from utility.observability import build_run_config
    config = build_run_config(st.session_state.thread_id, extra_tags=["streamlit"])
    run_id = config["run_id"]

    # Message channels accumulate per thread: remember where this turn starts.
    prev = agent.get_state(config).values or {}
    s_off, p_off = len(prev.get("search_messages", [])), len(prev.get("planner_messages", []))

    from utility import shared  # holds the Tavily capture buffer
    with shared._capture_lock:
        shared.TAVILY_CAPTURE.clear()

    payload = {
        "user_query": prompt, "messages": [], "tasks": [], "requires_synthesis": False,
        "agent_results": [], "final_answer": "", "search_messages": [], "planner_messages": [],
    }

    with st.status("Working on it...", expanded=True) as status:
        for update in agent.stream(payload, config=config, stream_mode="updates"):
            for node in update:
                if node in NODE_LABELS:
                    st.write(NODE_LABELS[node])
        status.update(label="Done", state="complete", expanded=False)

    values = agent.get_state(config).values
    with shared._capture_lock:
        tavily = list(shared.TAVILY_CAPTURE)
    data = extract_dashboard_data(values.get("search_messages", [])[s_off:],
                                  values.get("planner_messages", [])[p_off:], tavily)
    return {
        "query": prompt,
        "run_id": str(run_id),  # LangSmith trace id, used for user feedback
        "answer": values.get("final_answer") or "I couldn't produce an answer.",
        "tasks": [{"agent": t.source, "query": t.user_query} for t in values.get("tasks", [])],
        **data,
    }


# --------------------------------------------------------------------------- #
# Session state
# --------------------------------------------------------------------------- #
def new_chat():
    st.session_state.thread_id = f"ui-{uuid.uuid4().hex[:8]}"
    st.session_state.chat = []   # [{"role", "content", "run"?}]
    st.session_state.runs = []   # one entry per turn, feeds the dashboard


if "thread_id" not in st.session_state:
    new_chat()
    st.session_state.pending = None

# --------------------------------------------------------------------------- #
# Sidebar
# --------------------------------------------------------------------------- #
with st.sidebar:
    st.title("✈️ Travel Planner")
    page = st.radio("View", ["💬 Chat", "📊 Dashboard"], label_visibility="collapsed")
    st.divider()
    st.caption("Try an example")
    for ex in EXAMPLES:
        if st.button(ex, width='stretch', key=f"ex-{ex}"):
            st.session_state.pending = ex
            page = "💬 Chat"
    st.divider()
    if st.button("🗑️ New chat", width='stretch'):
        new_chat()
        st.session_state.pending = None
        st.rerun()


# --------------------------------------------------------------------------- #
# Chat page
# --------------------------------------------------------------------------- #
def render_feedback(run, key):
    """Thumbs up/down on an answer, sent to LangSmith as `user_score` on that turn's trace."""
    from utility.observability import tracing_enabled, log_feedback
    if not tracing_enabled() or not run.get("run_id"):
        return
    choice = st.feedback("thumbs", key=key)
    if choice is not None and run.get("feedback") != choice:
        run["feedback"] = choice
        log_feedback(run["run_id"], "user_score", score=float(choice))  # 1.0 = up, 0.0 = down


def render_chat():
    st.header("💬 Chat")
    if not st.session_state.chat:
        st.info("Ask about destinations, itineraries, flights or hotels. "
                "Use YYYY-MM-DD dates in the future for flight and hotel searches.")

    for i, msg in enumerate(st.session_state.chat):
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])
            run = msg.get("run")
            if run:
                render_feedback(run, key=f"fb-{i}")
            if run and (run["flights"] or run["hotels"] or run["images"]):
                st.caption(f"📊 {len(run['flights'])} flights · {len(run['hotels'])} hotels · "
                           f"{len(run['images'])} photos - see the Dashboard")

    prompt = st.chat_input("Ask me anything about your trip...") or st.session_state.pop("pending", None)
    if prompt:
        st.session_state.chat.append({"role": "user", "content": prompt})
        with st.chat_message("user"):
            st.markdown(prompt)
        with st.chat_message("assistant"):
            try:
                run = run_turn(prompt)
                st.markdown(run["answer"])
                st.session_state.runs.append(run)
                st.session_state.chat.append({"role": "assistant", "content": run["answer"], "run": run})
            except Exception as e:  # keep the UI alive on API/key errors
                st.error(f"Something went wrong: {e}")
                st.session_state.chat.append({"role": "assistant", "content": f"⚠️ Error: {e}"})
        st.rerun()


# --------------------------------------------------------------------------- #
# Dashboard page
# --------------------------------------------------------------------------- #
def fmt_duration(mins):
    if not isinstance(mins, (int, float)):
        return "-"
    return f"{int(mins) // 60}h {int(mins) % 60:02d}m"


def render_flights(flights):
    if not flights:
        st.caption("No flight results for this request.")
        return
    for f in flights:
        legs = f.get("legs") or []
        with st.container(border=True):
            head, price = st.columns([4, 1])
            logo = next((l.get("airline_logo") for l in legs if l.get("airline_logo")), None) or f.get("airline_logo")
            with head:
                c1, c2 = st.columns([1, 6])
                if logo:
                    c1.image(logo, width=48)
                c2.markdown(f"**{' → '.join(dict.fromkeys(l.get('airline') or '?' for l in legs))}**  \n"
                            f"⏱ {fmt_duration(f.get('duration_mins'))} · "
                            f"{'Non-stop' if len(legs) <= 1 else f'{len(legs) - 1} stop(s)'}")
            price.metric("Price", f"${f['price']}" if f.get("price") else "-")
            for l in legs:
                st.markdown(f"&nbsp;&nbsp;`{l.get('flight_number') or ''}` "
                            f"{l.get('departure') or ''} → {l.get('arrival') or ''}")


def render_hotels(hotels):
    if not hotels:
        st.caption("No hotel results for this request.")
        return
    cols = st.columns(3)
    for i, h in enumerate(hotels):
        with cols[i % 3].container(border=True):
            if h.get("thumbnail"):
                st.image(h["thumbnail"], width='stretch')
            st.markdown(f"**{h.get('name') or 'Hotel'}**")
            st.caption(h.get("stars") or "")
            a, b = st.columns(2)
            a.metric("Per night", h.get("price") or "-")
            b.metric("Rating", f"{h['rating']} ⭐" if h.get("rating") else "-",
                     help=f"{h.get('reviews')} reviews" if h.get("reviews") else None)


def render_gallery(images):
    if not images:
        st.caption("No photos came back for this request.")
        return
    cols = st.columns(3)
    for i, img in enumerate(images):
        with cols[i % 3]:
            st.image(img["url"], caption=(img["caption"] or "")[:90], width='stretch')


def render_sources(sources):
    if not sources:
        st.caption("No web sources were used for this request.")
        return
    for s in sources:
        with st.container(border=True):
            st.markdown(f"**[{s['title']}]({s['url']})**")
            if s["snippet"]:
                st.caption(s["snippet"] + "…")


def render_dashboard():
    st.header("📊 Trip dashboard")
    runs = st.session_state.runs
    if not runs:
        st.info("Nothing here yet. Ask something in the Chat view and the details will appear here.")
        return

    idx = st.selectbox("Showing results for", range(len(runs)), index=len(runs) - 1,
                       format_func=lambda i: f"{i + 1}. {runs[i]['query'][:80]}")
    run = runs[idx]

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Flights", len(run["flights"]))
    m2.metric("Hotels", len(run["hotels"]))
    m3.metric("Photos", len(run["images"]))
    m4.metric("Sources", len(run["sources"]))

    if run["images"]:
        st.image([i["url"] for i in run["images"][:4]], width=170)

    tab_over, tab_fl, tab_ho, tab_ph, tab_src = st.tabs(
        ["Overview", f"✈️ Flights ({len(run['flights'])})", f"🏨 Hotels ({len(run['hotels'])})",
         f"🖼️ Gallery ({len(run['images'])})", f"🔗 Sources ({len(run['sources'])})"])
    with tab_over:
        st.markdown(run["answer"])
        if run["tasks"]:
            with st.expander("How the request was routed"):
                for t in run["tasks"]:
                    st.markdown(f"- **{t['agent']}** → {t['query']}")
    with tab_fl:
        for n in filter(None, run["notes"]):
            st.warning(n)
        render_flights(run["flights"])
    with tab_ho:
        render_hotels(run["hotels"])
    with tab_ph:
        render_gallery(run["images"])
    with tab_src:
        render_sources(run["sources"])


if page == "💬 Chat":
    render_chat()
else:
    render_dashboard()
