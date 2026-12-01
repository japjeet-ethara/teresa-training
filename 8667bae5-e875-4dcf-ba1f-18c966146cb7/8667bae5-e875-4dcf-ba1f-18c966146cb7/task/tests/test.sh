#!/usr/bin/env bash
set -euo pipefail

: "${JUDGE_MODEL:?[FATAL] JUDGE_MODEL is required to grade this task}"
: "${JUDGE_API_KEY:?[FATAL] JUDGE_API_KEY is required to grade this task}"
: "${JUDGE_BASE_URL:?[FATAL] JUDGE_BASE_URL is required to grade this task}"

mkdir -p /app /logs/verifier
cp /logs/agent/trajectory.json /app/history.jsonl 2>/dev/null || : > /app/history.jsonl
cp /logs/artifacts/agent.patch /app/agent.patch 2>/dev/null || : > /app/agent.patch

# Answer: the LAST agent step carries the final answer in TWO places -- the
# step's own `message` and the finish tool call's message (`final_thought`, else
# `message`). Stage BOTH, newline-joined (dict.fromkeys drops an exact repeat);
# fall back to /logs/agent/answer.md only when both are empty.
python3 - <<'PY'
import json, pathlib


def _text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return " ".join(p.get("text", "") for p in value if isinstance(p, dict))
    return ""


def _last_step_message(doc):
    """The last agent step's own message on the trajectory."""
    steps = doc.get("steps") if isinstance(doc, dict) else None
    for step in reversed(steps or []):
        if isinstance(step, dict) and step.get("source") == "agent":
            return _text(step.get("message"))
    return ""


def _finish_message(doc):
    """The finish tool call's message: final_thought, else message."""
    steps = doc.get("steps") if isinstance(doc, dict) else None
    for step in reversed(steps or []):
        if not isinstance(step, dict) or step.get("source") != "agent":
            continue
        for call in step.get("tool_calls") or []:
            args = call.get("arguments") if isinstance(call, dict) else None
            if isinstance(args, dict):
                text = args.get("final_thought") or args.get("message")
                if isinstance(text, str) and text.strip():
                    return text
        return ""
    return ""


doc = {}
try:
    doc = json.loads(pathlib.Path("/app/history.jsonl").read_text(encoding="utf-8"))
except (OSError, ValueError):
    pass

# G17: stage BOTH fields of the last step, joined; never select one of them.
answer = "\n".join(dict.fromkeys(p for p in (_last_step_message(doc), _finish_message(doc)) if p.strip()))
if not answer.strip():
    p = pathlib.Path("/logs/agent/answer.md")
    answer = p.read_text(encoding="utf-8", errors="replace") if p.is_file() else ""
pathlib.Path("/app/answer.md").write_text(answer, encoding="utf-8")
PY

export OPENAI_API_KEY="${JUDGE_API_KEY}" OPENAI_BASE_URL="${JUDGE_BASE_URL}" OPENAI_API_BASE="${JUDGE_BASE_URL}"
export ANTHROPIC_API_KEY="${JUDGE_API_KEY}" ANTHROPIC_BASE_URL="${JUDGE_BASE_URL}"

exec rewardkit /tests --workspace /app --output /logs/verifier/reward.json --judge "${JUDGE_MODEL}"
