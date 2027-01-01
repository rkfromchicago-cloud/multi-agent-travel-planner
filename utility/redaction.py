"""PII / secret redaction applied to every trace *before* it leaves the process.

Hooked into the LangSmith client as an `anonymizer`, so it runs on the inputs and outputs of every
run (LLM prompts, tool args, tool results, final answers). The app itself still sees the original
text; only the copy uploaded to LangSmith is masked. Dates, airport codes, cities and prices are
deliberately left alone so traces stay debuggable.

Regex redaction is best-effort: it catches structured identifiers, NOT free-form names or addresses.
For those, add an NER step (e.g. Microsoft Presidio) in `_extra_redactions` below.

Env switches:
    LANGSMITH_REDACT=false        disable redaction (default: on)
    LANGSMITH_HIDE_IO=true        upload NO inputs/outputs at all (strictest; traces show structure only)
"""
import os
import re

# Order matters: more specific patterns first.
_RULES = [
    ("API_KEY", r"\b(?:sk-[A-Za-z0-9_\-]{16,}|lsv2_[A-Za-z0-9_]{16,}|tvly-[A-Za-z0-9\-]{16,}|AKIA[0-9A-Z]{16})\b"),
    ("EMAIL", r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}"),
    ("CARD", r"\b(?:\d[ \-]?){13,19}\b"),
    ("SSN", r"\b\d{3}-\d{2}-\d{4}\b"),
    ("IBAN", r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b"),
    # International (+..) or separated 10+ digit numbers. ISO dates (2027-03-10) have only 8 digits.
    ("PHONE", r"(?<![\w-])(?:\+\d[\d\s().\-]{8,}\d|\(?\d{3}\)?[\s.\-]\d{3}[\s.\-]\d{4})(?![\w-])"),
    # "passport A1234567" / "passport no. 123456789"
    ("PASSPORT", r"(?i)(?<=passport)(?:\s*(?:no\.?|number|#|:))?\s*[A-Z0-9]{6,9}\b"),
]
_COMPILED = [(name, re.compile(p)) for name, p in _RULES]


def _extra_redactions(text: str) -> str:
    """Hook for NER-based redaction of names/addresses (e.g. Presidio). No-op by default."""
    return text


def redact_text(text: str) -> str:
    for name, rx in _COMPILED:
        text = rx.sub(f"[REDACTED_{name}]", text)
    return _extra_redactions(text)


def redact(obj):
    """Recursively redact every string inside dicts/lists/tuples."""
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, dict):
        return {k: redact(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact(v) for v in obj]
    if isinstance(obj, tuple):
        return tuple(redact(v) for v in obj)
    return obj


def install_redacting_client() -> bool:
    """Make a redacting LangSmith client the global default used by LangChain/LangGraph tracing."""
    hide_io = os.getenv("LANGSMITH_HIDE_IO", "").lower() == "true"
    if os.getenv("LANGSMITH_REDACT", "true").lower() == "false" and not hide_io:
        return False
    import langsmith as ls
    from langsmith import Client
    if hide_io:
        client = Client(hide_inputs=True, hide_outputs=True)
    else:
        client = Client(anonymizer=redact)
    ls.configure(client=client)
    return True
