"""How long a model thinks before it answers, where that can be chosen.

The user has five levels, whatever the model: off, low, medium, high, xhigh. Medium, if nothing was
chosen. What a model calls its levels, and where they stand in a request, is different with
every service, and that is settled here:

1. nearest(): the level of the model that is meant. One that it does not have becomes the next
   higher one, or the highest. So "medium" is "high" for DeepSeek, GLM and Kimi, which have low,
   high and max (DeepSeek and GLM document the same for "medium"), and "xhigh" is their "max".
   "off" is "none", or the lowest level: many newer models always think, and answer "none" with an error
2. parameters(): the field of the request, by protocol and service

Which levels a model has comes from, in this order:

1. the service itself: an error that names the levels, or its list of models if that says
   so (kept in limits.json). Trying does not tell: some accept any word without an error, and
   "banana" then quietly means no thinking at all
2. the table below, by the name of the model. Source: models.dev and the documentation of
   each provider, 2026-12-17
3. nobody. Then a level is sent only if the user has chosen one, and the page says that it may
   do nothing
"""

import re

LEVELS = ("off", "low", "medium", "high", "xhigh")  # what the user can choose
USUAL = "medium"
KNOWN = ("none", *LEVELS[1:], "max")  # what a model may have. "none": it can also answer without thinking
_BEFORE = {"max": "xhigh", "minimal": "low", "none": "off"}  # what could be chosen in older versions, or is another word for it


def choice(text: str) -> str:
    """As it was written in a setting, which may be an old one."""
    text = text.strip().lower()
    return _BEFORE.get(text, text)


# the first that fits. An empty list: it thinks or does not, and nobody can change that here. Only "none": it can
# be turned off, and that is all
_TABLE = [(re.compile(name), tuple(levels.split())) for name, levels in (
    (r"^deepseek-(flash|pro|v[4-9])", "none low high max"),
    (r"^deepseek", ""),
    (r"^gpt-oss|^o[1-9]", "low medium high"),
    (r"^gpt-5(\.\d+)?-pro|^gpt-5\.\d+-pro", "medium high xhigh"),
    (r"^gpt-5\.1", "none low medium high"),
    (r"^gpt-5\.[2-5]", "none low medium high xhigh"),
    (r"^gpt-5\.|^gpt-6(-|\.1-)(luna|terra)|^gpt-6-sol", "none low medium high xhigh max"),
    (r"^gpt-5", "low medium high"),
    (r"^gpt-[6-9]", "low medium high xhigh max"),
    (r"^gpt", ""),
    # "" also where it can only be a number of tokens
    (r"^claude-(opus|sonnet)-5(?![.-]\d(?!\d))|^claude-(sonnet|haiku)-5[.-]5|^claude-opus-4[.-][78]", "none low medium high xhigh max"),
    (r"^claude-(fable|mythos|opus|sonnet|haiku)-5", "low medium high xhigh max"),
    (r"^claude-(opus|sonnet)-4[.-]6", "none low medium high max"),
    (r"^claude-opus-4[.-]5", "none low medium high"),
    (r"^claude", ""),
    (r"^gemini-2\.5-flash", "none low medium high"),
    (r"^gemini-(4-(neon|hydrogen))", "low medium high xhigh"),
    (r"^gemini-(2\.5-pro|[3-9]|pro|flash)", "low medium high"),
    (r"^glm-5\.2", "none high max"),
    (r"^glm-5\.[3-9]", "low high max"),
    (r"^glm-(4\.[5-9]|5)", "none"),
    (r"^kimi-k3", "low high max"),
    (r"^kimi-k2\.[56]", "none"),
    (r"^qwen4", "none low high xhigh"),
    (r"^qwen3\.8", "none low medium xhigh"),
    (r"^qwen(3\.[5-7]|-plus|-flash)", "none"),
    (r"^grok-4\.3", "none low medium high xhigh"),
    (r"^grok-4\.", "low medium high xhigh"),
    (r"^minimax-m(3\.1|4)", "low medium high xhigh max"),
    (r"^mistral-large", "low medium high"),
    (r"^(mistral-(medium|small)|magistral)", "none high"),
)]


def _bare(model: str) -> str:
    """Relays put the maker in front: "deepseek/deepseek-v4-pro", "us.anthropic.claude-…"."""
    name = model.lower().rsplit("/", 1)[-1]
    return re.sub(r"^.*anthropic\.", "", name)


def supported(model: str, told: list[str] | None = None) -> tuple[str, ...] | None:
    """told: by the service. Empty: there is nothing to choose. None: nobody knows."""
    if told is not None:
        return tuple(level for level in KNOWN if level in told)
    return next((levels for name, levels in _TABLE if name.search(_bare(model))), None)


def nearest(wanted: str, levels: tuple[str, ...] | None) -> str:
    """What the model calls this level. "": it has none."""
    if wanted == "off":
        wanted = "none"
    if levels is None or wanted in levels:
        return wanted
    levels = tuple(level for level in levels if level != "none")  # nobody has asked for that
    above = [level for level in levels if KNOWN.index(level) > KNOWN.index(wanted)]
    return above[0] if above else levels[-1] if levels else ""


def parameters(level: str, model: str, protocol: str, host: str = "", off: str | None = None) -> dict:
    """How this is said to a service, as arguments for chat.completions.create(). off: see after_thinking()"""
    if not level:
        return {}
    name = _bare(model)
    if level == "none":
        if protocol == "anthropic":
            return {"thinking": {"type": "between_tools" if re.search(r"^claude-sonnet-5[.-]5", name) else "disabled"}}
        if off == "reasoning":
            return {"extra_body": {"reasoning": {"effort": "none"}}}
        if host != "openrouter.ai":
            if name.startswith(("glm", "kimi")):
                return {"extra_body": {"thinking": {"type": "disabled"}}}
            if re.search(r"^qwen(3|-)", name):
                return {"extra_body": {"enable_thinking": False}}
    if protocol == "anthropic":  # also DeepSeek, at its address for this protocol
        said: dict = {"output_config": {"effort": level}}
        if name.startswith("claude") and not re.search(r"4[.-]5", name):
            # some do not think without it, and others do not show it
            said["thinking"] = {"type": "adaptive", "display": "summarized"}
        return said
    if host == "openrouter.ai":
        return {"extra_body": {"reasoning": {"effort": level}}}
    return {"reasoning_effort": level}


def after_thinking(off: str | None, protocol: str, host: str) -> str:
    """The model has thought although it was told not to, in the way `off`. What to try next: a relay may take no notice
    of the documented field, and follow the one of OpenRouter (seen with DeepSeek at one, 2026-12-23). "ignored": nothing helps."""
    return "reasoning" if off is None and protocol == "openai" and host != "openrouter.ai" else "ignored"


NAMES = ("reasoning_effort", "extra_body", "thinking", "output_config")  # what parameters() may set


def advertised(entry: dict) -> list[str] | None:
    """What a list of models says about one of them: OpenRouter, Codex, Anthropic."""
    found = None
    reasoning, capabilities = entry.get("reasoning"), entry.get("capabilities")
    if isinstance(reasoning, dict) and isinstance(reasoning.get("supported_efforts"), list):
        found = [*reasoning["supported_efforts"], *(["none"] if reasoning.get("mandatory") is False else [])]
    elif isinstance(entry.get("supported_reasoning_levels"), list):
        found = [level.get("effort") if isinstance(level, dict) else level for level in entry["supported_reasoning_levels"]]
    elif isinstance(capabilities, dict) and isinstance(capabilities.get("effort"), dict):
        thinking = capabilities.get("thinking")
        types = thinking.get("types") if isinstance(thinking, dict) else None
        ways = {**capabilities["effort"], **({"none": types.get("disabled")} if isinstance(types, dict) else {})}
        found = [level for level, can in ways.items() if isinstance(can, dict) and can.get("supported")]
    return None if found is None else [level for level in KNOWN if level in found]


def named_in(message: str, asked: str) -> list[str]:
    """The levels that an error offers instead of the one that was asked for."""
    text = message.lower()
    after = re.split(r"supported values?|must be one of|expected one of|allowed values?|valid values?|one of|input should be", text, maxsplit=1)
    words = re.findall(r"[a-z]+", after[-1]) if len(after) > 1 else []
    return [level for level in KNOWN if level in words and level != asked]
