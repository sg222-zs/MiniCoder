"""Interactive clarifying questions (ask_user) and post-turn follow-up cards (suggest_next).

Two distinct channels:
- ask_user: mid-turn blocking clarification with 1-3 structured questions, explicit
  recommended/safe options, per-mode frequency caps, and optional timeout auto-fallback
  to the safe option (only for low-impact reversible choices).
- suggest_next: non-blocking post-turn action card emitted with turn_finished when one
  clear next step exists.
"""

from typing import ClassVar

from .base import Tool

ASK_MODES = ("auto", "plan", "off")
ASK_TIMEOUTS = (0, 30, 60, 180)
MAX_QUESTIONS = 3
MAX_OPTIONS = 4


def normalize_questions(raw) -> list[dict]:
    """Validate and normalize questions for ask_user. Raises ValueError on bad schema."""
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_QUESTIONS:
        raise ValueError(f"questions must be a list of 1 to {MAX_QUESTIONS} items")
    normalized = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            raise TypeError(f"question {idx} must be an object")
        qid = str(item.get("id") or f"q{idx}").strip() or f"q{idx}"
        if qid in seen_ids:
            qid = f"q{idx}"
        seen_ids.add(qid)
        qtext = item.get("question")
        if not isinstance(qtext, str) or not qtext.strip():
            raise ValueError(f"question {idx} needs a non-empty 'question'")
        header = str(item.get("header") or "").strip()[:24]
        multi = bool(item.get("multi_select", False))
        impact = str(item.get("impact") or "low").strip().lower()
        if impact not in ("low", "high"):
            raise ValueError(f"question {idx} impact must be 'low' or 'high'")
        raw_options = item.get("options")
        if not isinstance(raw_options, list) or not 2 <= len(raw_options) <= MAX_OPTIONS:
            raise ValueError(f"question {idx} needs 2 to {MAX_OPTIONS} options")
        options = []
        seen_labels: set[str] = set()
        for j, opt in enumerate(raw_options, 1):
            if not isinstance(opt, dict):
                raise TypeError(f"question {idx} option {j} must be an object")
            label = opt.get("label")
            if not isinstance(label, str) or not label.strip():
                raise ValueError(f"question {idx} option {j} needs a non-empty 'label'")
            label = label.strip()
            if label in seen_labels:
                raise ValueError(f"question {idx} has duplicate option label {label!r}")
            seen_labels.add(label)
            desc = str(opt.get("description") or "").strip()
            options.append({
                "label": label,
                "description": desc,
                "recommended": bool(opt.get("recommended", False)),
                "safe": bool(opt.get("safe", False)),
            })
        # Guarantee at most one recommended and exactly one safe option.
        rec_seen = False
        for opt in options:
            if opt["recommended"]:
                if rec_seen:
                    opt["recommended"] = False
                rec_seen = True
        safe_idx = next((i for i, o in enumerate(options) if o["safe"]), None)
        if safe_idx is None:
            safe_idx = next((i for i, o in enumerate(options) if o["recommended"]), 0)
        for i, opt in enumerate(options):
            opt["safe"] = i == safe_idx
        normalized.append({
            "id": qid,
            "header": header,
            "question": qtext.strip(),
            "multi_select": multi,
            "impact": impact,
            "options": options,
        })
    return normalized


def safe_answers(questions: list[dict]) -> dict[str, list[str]]:
    """Default conservative answers for every question."""
    out: dict[str, list[str]] = {}
    for q in questions:
        safe = next((o["label"] for o in q["options"] if o.get("safe")), q["options"][0]["label"])
        out[q["id"]] = [safe]
    return out


def format_outcome(questions: list[dict], status: str, answers: dict, reason: str = "") -> str:
    """Plain-text summary handed back to the model as the tool result."""
    lines = []
    if status == "answered":
        lines.append("User answered:")
    elif status == "timed_out":
        lines.append("No response before timeout. Auto-selected the safe default option(s); mention this assumption in your reply:")
    elif status == "dismissed":
        lines.append("User dismissed the question without answering. Proceed with the safe default option(s) and state your assumption:")
    else:
        lines.append(reason or "Proceed with the safe default option(s) and mention your assumption at the end:")
    for q in questions:
        picked = answers.get(q["id"])
        if isinstance(picked, list):
            chosen = ", ".join(str(x) for x in picked if str(x).strip())
        elif isinstance(picked, str):
            chosen = picked.strip()
        else:
            chosen = ""
        if not chosen:
            chosen = next((o["label"] for o in q["options"] if o.get("safe")), q["options"][0]["label"])
        lines.append(f"- {q['question']} -> {chosen}")
    return "\n".join(lines)


class AskUserTool(Tool):
    name = "ask_user"
    description = (
        "Ask the user 1 to 3 concise multiple-choice questions when genuine ambiguity blocks the work "
        "and inspecting files or commands cannot resolve it. Mark one recommended option and one safe "
        "conservative option (used if unattended or timed out). Never use this for permission approval "
        "or minor reversible details."
    )
    parameters: ClassVar[dict] = {
        "type": "object",
        "properties": {
            "questions": {
                "type": "array",
                "minItems": 1,
                "maxItems": MAX_QUESTIONS,
                "description": "1 to 3 related clarifying questions combined into one prompt.",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string", "description": "Short identifier, e.g. 'scope' or 'q1'"},
                        "header": {"type": "string", "description": "Short badge/tab label (at most 12 chars)"},
                        "question": {"type": "string", "description": "Complete, clear question text"},
                        "multi_select": {"type": "boolean", "description": "True if multiple options can be selected"},
                        "impact": {
                            "type": "string",
                            "enum": ["low", "high"],
                            "description": "'low' for reversible choices eligible for timeout safe fallback; 'high' for major or irreversible choices that must wait for the user.",
                        },
                        "options": {
                            "type": "array",
                            "minItems": 2,
                            "maxItems": MAX_OPTIONS,
                            "items": {
                                "type": "object",
                                "properties": {
                                    "label": {"type": "string", "description": "Concise option label"},
                                    "description": {"type": "string", "description": "Trade-off or implication"},
                                    "recommended": {"type": "boolean", "description": "True for the recommended choice"},
                                    "safe": {"type": "boolean", "description": "True for the conservative safe fallback on timeout"},
                                },
                                "required": ["label"],
                            },
                        },
                    },
                    "required": ["question", "options"],
                },
            },
        },
        "required": ["questions"],
    }

    def __init__(self, ask=None):
        self._ask = ask  # (questions, timeout_s) -> {"status": ..., "answers": ...}
        self._agent = None  # wired by Agent.__init__

    def execute(self, questions: list) -> str:
        try:
            normalized = normalize_questions(questions)
        except (TypeError, ValueError) as exc:
            return f"Error: {exc}"

        agent = self._agent
        defaults = safe_answers(normalized)
        if agent is None or self._ask is None:
            return format_outcome(normalized, "auto", defaults, "No interactive UI attached. Auto-selected safe default option(s):")
        if agent.is_worker:
            return format_outcome(normalized, "auto", defaults, "Sub-agents cannot prompt the user. Auto-selected safe default option(s):")
        if agent.run and agent.run.unattended:
            return format_outcome(normalized, "auto", defaults, "Unattended task cannot prompt the user. Auto-selected safe default option(s):")

        ask_mode = getattr(agent, "ask_mode", "auto")
        if ask_mode == "off":
            return format_outcome(normalized, "auto", defaults, "Clarifying questions are disabled in settings. Auto-selected safe default option(s):")
        if ask_mode == "plan" and not agent.plan_mode:
            return format_outcome(normalized, "auto", defaults, "Clarifying questions are enabled for Plan mode only. Auto-selected safe default option(s):")

        perm_mode = agent.permission.mode if agent.permission is not None else "review"
        if not agent.plan_mode and perm_mode == "full":
            return format_outcome(normalized, "auto", defaults, "Full access mode does not interrupt. Auto-selected safe default option(s):")

        limit = 2 if agent.plan_mode else 1
        if agent._asks_in_turn >= limit:
            return format_outcome(
                normalized, "auto", defaults,
                f"Question limit ({limit}) reached for this turn. Proceed with the safe default option(s) and list assumptions at the end:",
            )

        agent._asks_in_turn += 1
        # Plan mode and high-impact questions never silently auto-continue on timeout.
        has_high = any(q["impact"] == "high" for q in normalized)
        timeout_s = 0 if (agent.plan_mode or has_high) else max(0, int(getattr(agent, "ask_timeout", 60)))

        outcome = self._ask(normalized, timeout_s)
        status = outcome.get("status", "dismissed")
        answers = outcome.get("answers") or defaults
        return format_outcome(normalized, status, answers)


def normalize_suggestion(question: str, actions: list, summary: str = "") -> dict:
    if not isinstance(question, str) or not question.strip():
        raise ValueError("question must be a non-empty string")
    if not isinstance(summary, str):
        raise TypeError("summary must be a string")
    if not isinstance(actions, list) or not 1 <= len(actions) <= 3:
        raise ValueError("actions must be a list of 1 to 3 items")
    cleaned = []
    for i, item in enumerate(actions, 1):
        if not isinstance(item, dict):
            raise TypeError(f"action {i} must be an object")
        label = item.get("label")
        if not isinstance(label, str) or not label.strip():
            raise ValueError(f"action {i} needs a non-empty 'label'")
        prompt = item.get("prompt", "")
        if prompt is None:
            prompt = ""
        if not isinstance(prompt, str):
            raise TypeError(f"action {i} 'prompt' must be a string")
        cleaned.append({
            "label": label.strip()[:60],
            "prompt": prompt.strip(),
            "primary": bool(item.get("primary", False)),
        })
    if not any(a["prompt"] for a in cleaned):
        raise ValueError("at least one action must provide a non-empty 'prompt'")
    primary_idx = next((i for i, a in enumerate(cleaned) if a["primary"] and a["prompt"]), None)
    if primary_idx is None:
        primary_idx = next(i for i, a in enumerate(cleaned) if a["prompt"])
    for i, a in enumerate(cleaned):
        a["primary"] = i == primary_idx
    return {
        "summary": summary.strip()[:400],
        "question": question.strip()[:240],
        "actions": cleaned,
    }


class SuggestNextTool(Tool):
    name = "suggest_next"
    description = (
        "Queue a non-blocking follow-up card shown beneath your final reply when there is one clear, "
        "concrete next step (e.g. start the next planned item, close a test window, run full tests or commit). "
        "Skip this for simple Q&A, incomplete work, or Plan mode."
    )
    parameters: ClassVar[dict] = {
        "type": "object",
        "properties": {
            "summary": {"type": "string", "description": "Optional 1-2 sentence status summary shown above the question"},
            "question": {"type": "string", "description": "One concise direct question for the next step"},
            "actions": {
                "type": "array",
                "minItems": 1,
                "maxItems": 3,
                "items": {
                    "type": "object",
                    "properties": {
                        "label": {"type": "string", "description": "Short button label"},
                        "prompt": {"type": "string", "description": "User message sent when clicked; leave empty for a dismiss button like 'Not now'"},
                        "primary": {"type": "boolean", "description": "True for the recommended Ctrl+Enter action"},
                    },
                    "required": ["label"],
                },
            },
        },
        "required": ["question", "actions"],
    }

    def __init__(self):
        self._agent = None

    def execute(self, question: str, actions: list, summary: str = "") -> str:
        try:
            suggestion = normalize_suggestion(question, actions, summary)
        except (TypeError, ValueError) as exc:
            return f"Error: {exc}"
        agent = self._agent
        if agent is None or agent.is_worker or agent.plan_mode or (agent.run and agent.run.unattended) or not getattr(agent, "suggest_next_enabled", True):
            return "Follow-up card skipped in current mode."
        agent._pending_suggestion = suggestion
        return "Follow-up card queued for after your reply. Finish your reply concisely without repeating the buttons."
