"""LangSmith observability: tracing setup, per-run config, and user feedback.

LangChain / LangGraph / deepagents trace automatically once tracing is enabled via env vars:

    LANGSMITH_TRACING=true
    LANGSMITH_API_KEY=lsv2_...
    LANGSMITH_PROJECT=travel-planner        # optional, defaults to "travel-planner"
    LANGSMITH_ENDPOINT=https://eu.api.smith.langchain.com   # optional (EU region / self-hosted)

If tracing is off or the key is missing the app runs normally and every helper here is a no-op.
"""
import os
import uuid
from typing import Optional

DEFAULT_PROJECT = "travel-planner"


def setup_tracing() -> bool:
    """Normalise env vars and report whether tracing is active. Call after load_dotenv()."""
    # Accept the legacy LANGCHAIN_* names too.
    if os.getenv("LANGCHAIN_TRACING_V2", "").lower() == "true":
        os.environ.setdefault("LANGSMITH_TRACING", "true")
    if os.getenv("LANGCHAIN_API_KEY"):
        os.environ.setdefault("LANGSMITH_API_KEY", os.environ["LANGCHAIN_API_KEY"])

    enabled = os.getenv("LANGSMITH_TRACING", "").lower() == "true"
    if enabled and not os.getenv("LANGSMITH_API_KEY"):
        print("[observability] LANGSMITH_TRACING=true but LANGSMITH_API_KEY is missing; tracing disabled.")
        os.environ["LANGSMITH_TRACING"] = "false"
        return False
    if enabled:
        os.environ.setdefault("LANGSMITH_PROJECT", DEFAULT_PROJECT)
        # Don't block a user request on trace upload.
        os.environ.setdefault("LANGSMITH_TRACING_BACKGROUND", "true")
        # Mask PII/secrets in everything uploaded to LangSmith (see utility/redaction.py).
        from utility.redaction import install_redacting_client
        install_redacting_client()
    return enabled


def tracing_enabled() -> bool:
    return os.getenv("LANGSMITH_TRACING", "").lower() == "true"


def build_run_config(thread_id: str, *, run_name: str = "travel-planner-turn",
                     extra_tags: Optional[list] = None, extra_metadata: Optional[dict] = None) -> dict:
    """RunnableConfig for one graph invocation.

    * thread_id        - LangGraph checkpoint key AND (as metadata) groups a conversation into a
                         LangSmith Thread, so multi-turn chats are viewable together.
    * run_id           - pre-generated so the UI can attach feedback / link to the trace.
    * tags / metadata  - filterable in LangSmith (environment, app version, model).
    """
    metadata = {
        "thread_id": thread_id,                       # LangSmith groups runs into Threads by this key
        "environment": os.getenv("APP_ENV", "dev"),
        "app_version": os.getenv("APP_VERSION", "dev"),
        "chat_model": os.getenv("OPENAI_CHAT_MODEL", "gpt-4o-mini"),
        **(extra_metadata or {}),
    }
    return {
        "run_name": run_name,
        "run_id": uuid.uuid4(),
        "tags": ["travel-planner", f"env:{metadata['environment']}", *(extra_tags or [])],
        "metadata": metadata,
        "configurable": {"thread_id": thread_id},
    }


def _client():
    from langsmith import Client
    return Client()


def log_feedback(run_id, key: str, score: Optional[float] = None, comment: Optional[str] = None) -> bool:
    """Attach user feedback (e.g. key='user_score', score=1/0) to a trace. Never raises."""
    if not tracing_enabled():
        return False
    try:
        _client().create_feedback(run_id=run_id, key=key, score=score, comment=comment)
        return True
    except Exception as e:  # observability must never break the app
        print(f"[observability] feedback failed: {e}")
        return False


def trace_url(run_id) -> Optional[str]:
    """Best-effort deep link to a trace (needs the run to have been uploaded)."""
    if not tracing_enabled():
        return None
    try:
        return _client().read_run(run_id).url
    except Exception:
        return None


def require_langsmith():
    """Fail fast with a readable message if the LangSmith key is missing/invalid (for scripts)."""
    import sys
    from dotenv import load_dotenv
    load_dotenv()
    if not os.getenv("LANGSMITH_API_KEY"):
        sys.exit("LANGSMITH_API_KEY is not set. Add it to .env (create one at smith.langchain.com > Settings > API Keys).")
    try:
        next(iter(_client().list_datasets(limit=1)), None)
    except Exception as e:
        endpoint = os.getenv("LANGSMITH_ENDPOINT", "https://api.smith.langchain.com")
        sys.exit(f"LangSmith rejected the API key ({endpoint}): {str(e)[:200]}\n"
                 "Check: key copied in full (starts with lsv2_), not revoked, and region - EU accounts need "
                 "LANGSMITH_ENDPOINT=https://eu.api.smith.langchain.com. A key exported in your shell "
                 "overrides .env: run `echo $LANGSMITH_API_KEY | cut -c1-8` and `unset` it if stale.")
