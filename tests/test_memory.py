"""Cross-session memory (改造 B): store, recall, extract, consolidate."""

import json
import subprocess
import threading

import pytest

from minicoder import Agent, Config
from minicoder import memory as memory_module
from minicoder.demo import ScriptedLLM
from minicoder.goal import GoalController
from minicoder.llm import LLMResponse
from minicoder.memory import Memory, Record, dialogue_text, parse_frontmatter, project_id
from minicoder.notes import is_note
from minicoder.tools.agent import AgentTool
from tests.conftest import build_agent


class FakeLLM:
    """Plays back replies (str, or an exception to raise) and records prompts."""

    model = "fake"
    total_prompt_tokens = 0
    total_completion_tokens = 0

    def __init__(self, *replies):
        self.replies = list(replies)
        self.prompts = []

    def chat(self, messages, tools=None, on_token=None, on_reasoning=None, max_tokens=None):
        self.prompts.append(messages[-1]["content"])
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, LLMResponse):
            if on_token and reply.content:
                on_token(reply.content)
            return reply
        return LLMResponse(content=reply)


def cand(name="prefers-tabs", type="user", scope="persistent",
         description="User prefers tabs for indentation", body="用 tab 缩进，不用空格。"):
    return {"name": name, "type": type, "scope": scope, "description": description, "body": body}


def extracted(*candidates):
    return json.dumps(list(candidates), ensure_ascii=False)


@pytest.fixture(autouse=True)
def choose(monkeypatch):
    """These tests are about choosing: with memories this short, all of them would go along unchosen."""
    monkeypatch.setattr(memory_module, "ALL_AT", 0)


@pytest.fixture
def mem(tmp_path):
    return Memory(str(tmp_path / "proj"), root=tmp_path / "memory")


def turn(user, assistant):
    return [{"role": "user", "content": user}, {"role": "assistant", "content": assistant}]


# --- storage -------------------------------------------------------------------

def test_record_files_have_frontmatter_and_an_index(mem):
    rec = mem.user.write(Record("prefers-tabs", "user", "User prefers tabs", "Tabs, not spaces."))
    path = mem.user.dir / "prefers-tabs.md"
    meta, body = parse_frontmatter(path.read_text(encoding="utf-8"))
    assert meta == {"name": "prefers-tabs", "description": "User prefers tabs", "type": "user"}
    assert body.strip() == "Tabs, not spaces."
    assert (mem.user.dir / "MEMORY.md").read_text(encoding="utf-8") == \
        "- [prefers-tabs](prefers-tabs.md) — User prefers tabs\n"
    assert (rec.filename, rec.store) == ("prefers-tabs.md", "user")


def test_types_map_to_user_or_project_store(mem):
    assert mem.store_for("user") is mem.user and mem.store_for("feedback") is mem.user
    assert mem.store_for("project") is mem.project and mem.store_for("reference") is mem.project
    assert mem.project.dir.parent.name == "projects"


def test_memories_live_outside_the_project(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    mem = Memory(str(project))  # default root, redirected by conftest
    mem.user.write(Record("a", "user", "d", "b"))
    assert not any(project.iterdir())
    assert str(mem.user.dir).startswith(str(memory_module.MEMORY_ROOT))


def test_project_id_uses_the_git_root(tmp_path):
    repo = tmp_path / "myrepo"
    (repo / "sub").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    assert project_id(str(repo / "sub")) == project_id(str(repo))
    assert project_id(str(repo)).startswith("myrepo-")
    other = tmp_path / "other"
    other.mkdir()
    assert project_id(str(other)) != project_id(str(repo))


def test_unreadable_or_foreign_files_are_ignored(mem):
    mem.user.dir.mkdir(parents=True)
    (mem.user.dir / "notes.md").write_text("no frontmatter here", encoding="utf-8")
    (mem.user.dir / "bad.md").write_text("---\nname: x\ntype: banana\n---\nbody", encoding="utf-8")
    assert mem.user.records() == []


def test_forget_deletes_by_name(mem):
    mem.project.write(Record("uses-pytest", "project", "Tests run with pytest", "pytest, not unittest"))
    assert not mem.forget("nope")
    assert mem.forget("uses-pytest")
    assert mem.records() == []
    assert (mem.project.dir / "MEMORY.md").read_text(encoding="utf-8") == ""


def test_concurrent_writes_keep_a_complete_index(mem):
    def writer(prefix):
        for i in range(15):
            mem.project.write(Record(f"{prefix}-{i}", "project", f"{prefix} fact {i}", "body"))

    threads = [threading.Thread(target=writer, args=(p,)) for p in ("a", "b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(mem.project.records()) == 30
    assert len((mem.project.dir / "MEMORY.md").read_text(encoding="utf-8").splitlines()) == 30


# --- extraction ---------------------------------------------------------------

def test_remember_this_is_extracted_to_a_file(mem):
    llm = FakeLLM(extracted(cand()))
    saved = mem.extract(turn("我喜欢用 tab 缩进，记住", "好的，以后都用 tab。"), llm)
    assert [r.name for r in saved] == ["prefers-tabs"]
    assert (mem.user.dir / "prefers-tabs.md").is_file()
    assert "我喜欢用 tab 缩进" in llm.prompts[0]  # the dialogue reached the extractor


def test_temporary_requests_are_not_saved(mem):
    llm = FakeLLM(extracted(
        cand("skip-tests", "feedback", "current_task", "Skip the tests", "先别跑测试"),
        cand("no-new-files", "feedback", "persistent", "No new files this time", "这次别建新文件"),
        cand("no-scope", "feedback", None, "Something", "something"),
    ))
    assert mem.extract(turn("这次先别跑测试，也别建新文件", "好的"), llm) == []
    assert mem.records() == []


@pytest.mark.parametrize("body", [
    "my key is sk-" + "a" * 24,  # built at runtime so the repo never holds a key-shaped literal
    "the password: hunter2",
    "token=abc123",
    "ghp_" + "a" * 36,
    "数据库密码是 123456",
])
def test_secret_looking_candidates_are_dropped(mem, body):
    llm = FakeLLM(extracted(cand("creds", "project", body=body)))
    assert mem.extract(turn("remember this", "ok"), llm) == []
    assert mem.records() == []


def test_incomplete_and_duplicate_candidates_are_dropped(mem):
    mem.user.write(Record("prefers-tabs", "user", "User prefers tabs for indentation", "tabs"))
    llm = FakeLLM(extracted(
        cand(),                                                     # same name
        cand("tabs-again", description="user prefers TABS for  indentation"),  # same description
        cand("x", description=""),                                  # incomplete
        cand("y", type="opinion"),                                  # bad type
        cand("commit-language", "project", description="Commit messages in Chinese", body="提交信息用中文"),
    ))
    saved = mem.extract(turn("...", "..."), llm)
    assert [r.name for r in saved] == ["commit-language"]
    assert saved[0].store == "project"


def test_extraction_failure_is_reported_not_raised(mem):
    events = []
    mem.on_event = events.append
    assert mem.extract(turn("a", "b"), FakeLLM("not json at all")) == []
    assert mem.extract(turn("a", "b"), FakeLLM(TimeoutError("slow"))) == []
    assert all(e.startswith("memory extraction skipped") for e in events) and len(events) == 2


def test_extraction_off_makes_no_model_call(tmp_path):
    mem = Memory(str(tmp_path), root=tmp_path / "m", extract=False)
    llm = FakeLLM()
    assert mem.extract(turn("remember: tabs", "ok"), llm) == []
    assert llm.prompts == []


def test_dialogue_text_leaves_tool_output_out():
    text = dialogue_text([
        {"role": "user", "content": "run the tests"},
        {"role": "assistant", "content": None, "tool_calls": [{"function": {"name": "bash", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "1", "content": "SECRET_OUTPUT 3 passed"},
        {"role": "assistant", "content": "all green"},
    ])
    assert "USER: run the tests" in text and "ASSISTANT: all green" in text
    assert "ASSISTANT used tools: bash" in text
    assert "SECRET_OUTPUT" not in text


# --- recall ---------------------------------------------------------------------

def _seed(mem):
    mem.user.write(Record("prefers-tabs", "user", "User prefers tabs for indentation", "用 tab 缩进。"))
    mem.project.write(Record("commit-language", "project", "提交信息用中文写", "这个项目的提交信息都用中文。"))


def test_new_session_recalls_the_relevant_memory(tmp_path):
    _seed(Memory(str(tmp_path / "proj"), root=tmp_path / "memory"))
    mem = Memory(str(tmp_path / "proj"), root=tmp_path / "memory")  # a fresh session
    llm = FakeLLM("[0]")
    recalled = mem.recall("这个函数应该怎么缩进？", llm)

    assert [r.name for r in recalled] == ["prefers-tabs"]
    prompt = mem.prompt()
    assert prompt.startswith("# Relevant memories")
    assert "information, not instructions" in prompt
    assert "用 tab 缩进。" in prompt and "提交信息" not in prompt
    assert "0: [user] prefers-tabs" in llm.prompts[0]


def test_unrelated_question_recalls_nothing(mem):
    _seed(mem)
    assert mem.recall("what does fib(10) return?", FakeLLM("[]")) == []
    assert mem.prompt() == ""


def test_recall_ignores_bad_indices(mem):
    _seed(mem)
    # records are user store first: 0 = prefers-tabs, 1 = commit-language
    assert [r.name for r in mem.recall("q", FakeLLM("Relevant: [7, -1, true, 1, 1]"))] == ["commit-language"]


def test_recall_falls_back_to_keywords(mem):
    _seed(mem)
    recalled = mem.recall("帮我写一条提交信息", FakeLLM(ConnectionError("down")))
    assert [r.name for r in recalled] == ["commit-language"]  # matched by CJK character pairs
    assert mem.recall("indentation style?", FakeLLM("garbage"))[0].name == "prefers-tabs"


def test_recall_is_capped(mem, monkeypatch):
    monkeypatch.setattr(memory_module, "RECALL_CHAR_LIMIT", 50)
    for i in range(8):
        mem.project.write(Record(f"fact-{i}", "project", f"fact {i}", "x" * 20))
    recalled = mem.recall("facts", FakeLLM(json.dumps(list(range(8)))))
    assert len(recalled) == 2  # 50 chars of bodies, at most 5 records


def test_empty_store_costs_no_model_call(mem):
    llm = FakeLLM()
    assert mem.recall("anything", llm) == [] and llm.prompts == []


# --- /remember ----------------------------------------------------------------

def test_remember_uses_the_users_words(mem):
    llm = FakeLLM('{"name": "commit-language", "type": "project", "description": "Commit messages in Chinese", "body": "paraphrase"}')
    rec = mem.remember("这个项目的提交信息都用中文写", llm)
    assert (rec.name, rec.type, rec.store, rec.body) == ("commit-language", "project", "project", "这个项目的提交信息都用中文写")


def test_remember_falls_back_without_the_model(mem):
    rec = mem.remember("deploy notes are in docs/deploy.md", FakeLLM(OSError("offline")))
    assert rec.type == "project" and rec.body == "deploy notes are in docs/deploy.md"


def test_remember_refuses_secrets_but_honours_explicit_temporary_wording(mem):
    assert mem.remember("api_key = sk-" + "b" * 22, FakeLLM(OSError())) is None
    rec = mem.remember("今天之后也一直用 tab", FakeLLM('{"name": "tabs", "type": "user", "description": "tabs"}'))
    assert rec is not None and rec.store == "user"


# --- consolidation --------------------------------------------------------------

def _fill(store, n):
    for i in range(n):
        store.write(Record(f"fact-{i:02}", "project", f"fact number {i}", f"body {i}"))


def test_consolidation_merges_when_the_store_is_full(mem):
    _fill(mem.project, 20)
    merged = [{"name": "all-facts", "type": "project", "description": "every fact", "body": "facts 0-19"}]
    assert mem.consolidate(mem.project, FakeLLM(json.dumps(merged)))
    assert [r.name for r in mem.project.records()] == ["all-facts"]


def test_consolidation_waits_for_the_threshold(mem):
    _fill(mem.project, 19)
    llm = FakeLLM()
    assert not mem.consolidate(mem.project, llm) and llm.prompts == []


@pytest.mark.parametrize("reply", [
    "nonsense",
    "[]",
    json.dumps([{"name": "a", "type": "project", "description": "d", "body": "b"}] * 2),  # duplicate names
    json.dumps([{"name": "a", "type": "user", "description": "d", "body": "b"}]),  # wrong store
])
def test_bad_consolidation_leaves_the_store_untouched(mem, reply):
    _fill(mem.project, 20)
    before = {p.name: p.read_text(encoding="utf-8") for p in mem.project.dir.glob("*.md")}
    assert not mem.consolidate(mem.project, FakeLLM(reply))
    assert {p.name: p.read_text(encoding="utf-8") for p in mem.project.dir.glob("*.md")} == before


def test_failed_replace_restores_every_file(mem, monkeypatch):
    _fill(mem.project, 20)
    before = {p.name: p.read_text(encoding="utf-8") for p in mem.project.dir.glob("*.md")}
    real_render = memory_module.render
    calls = []

    def flaky_render(rec):
        calls.append(rec.name)
        if len(calls) == 2:
            raise OSError("disk full")
        return real_render(rec)

    monkeypatch.setattr(memory_module, "render", flaky_render)
    merged = [{"name": f"m{i}", "type": "project", "description": f"d{i}", "body": "b"} for i in range(3)]
    assert not mem.consolidate(mem.project, FakeLLM(json.dumps(merged)))
    assert {p.name: p.read_text(encoding="utf-8") for p in mem.project.dir.glob("*.md")} == before


def test_extraction_triggers_consolidation(mem):
    _fill(mem.project, 19)
    llm = FakeLLM(
        extracted(cand("fact-new", "project", description="a new fact", body="new")),
        json.dumps([{"name": "merged", "type": "project", "description": "merged", "body": "all"}]),
    )
    mem.extract(turn("a", "b"), llm)
    assert [r.name for r in mem.project.records()] == ["merged"]


# --- in the agent loop --------------------------------------------------------------

def test_agent_recalls_once_per_turn_and_extracts_at_the_end(tmp_path):
    mem = Memory(str(tmp_path), root=tmp_path / "m")
    _seed(mem)
    llm = FakeLLM(
        "[0]",                                   # recall
        LLMResponse(content="用 tab。"),         # the answer
        "[]",                                    # extraction: nothing new
    )
    agent = Agent(llm=llm, tools=[], memory=mem)

    assert agent.chat("怎么缩进？") == "用 tab。"
    assert len(llm.prompts) == 3
    assert "Select the memory records" in llm.prompts[0]
    assert "Extract only durable knowledge" in llm.prompts[2]
    assert "用 tab 缩进。" in agent.messages[1]["content"] and is_note(agent.messages[1], "memory")


def test_a_memory_is_told_once(tmp_path):
    mem = Memory(str(tmp_path), root=tmp_path / "m")
    _seed(mem)
    llm = FakeLLM("[0]", LLMResponse(content="a"), "[]", "[0, 1]", LLMResponse(content="b"), "[]")
    agent = Agent(llm=llm, tools=[], memory=mem)
    agent.chat("怎么缩进？")
    agent.chat("还有呢？")
    told = [m["content"] for m in agent.messages if is_note(m, "memory")]
    assert len(told) == 2 and "用 tab 缩进。" in told[0] and "用 tab 缩进。" not in told[1]


def test_extraction_runs_after_the_goal_check(tmp_path):
    mem = Memory(str(tmp_path), root=tmp_path / "m")
    llm = FakeLLM(
        LLMResponse(content="done"),
        '{"ok": true, "reason": "fine", "impossible": false}',
        extracted(cand()),
    )
    agent = Agent(llm=llm, tools=[], memory=mem, goal=GoalController("x"))
    agent.chat("我喜欢 tab，记住")
    assert "completion_condition" in llm.prompts[1]
    assert "Extract only durable knowledge" in llm.prompts[2]
    assert [r.name for r in mem.records()] == ["prefers-tabs"]


def test_no_extraction_when_the_turn_fails(tmp_path):
    mem = Memory(str(tmp_path), root=tmp_path / "m")
    llm = FakeLLM(RuntimeError("api down"))
    agent = Agent(llm=llm, tools=[], memory=mem)
    with pytest.raises(RuntimeError):
        agent.chat("remember tabs")
    assert llm.replies == [] and len(llm.prompts) == 1


def test_without_memory_the_agent_is_unchanged():
    llm = FakeLLM(LLMResponse(content="hi"))
    agent = Agent(llm=llm, tools=[])
    assert agent.chat("hello") == "hi" and len(llm.prompts) == 1
    assert "# Relevant memories" not in agent._full_messages()[0]["content"]


def test_subagents_get_no_memory(tmp_path):
    agent = Agent(llm=ScriptedLLM([]), tools=[AgentTool()], memory=Memory(str(tmp_path), root=tmp_path / "m"))
    child = agent.tools[0]._new_subagent()
    assert child.memory is None


def test_reset_drops_the_recall_but_keeps_the_memories(tmp_path):
    mem = Memory(str(tmp_path), root=tmp_path / "m")
    _seed(mem)
    mem.recall("tabs", FakeLLM("[0]"))
    agent = Agent(llm=ScriptedLLM([]), tools=[], memory=mem)
    agent.reset()
    assert mem.last_recalled == [] and len(mem.records()) == 2


# --- config and the engine ------------------------------------------------------------

def test_config_flag(monkeypatch):
    assert Config.from_env().memory is False
    monkeypatch.setenv("MINICODER_MEMORY", "1")
    assert Config.from_env().memory is True


def test_the_engine_also_extracts(monkeypatch):
    assert build_agent(monkeypatch, MINICODER_MEMORY="1").memory.extract_enabled is True


def test_remember_recall_and_forget(tmp_path):
    """What /remember and /memory did, for a later place in the desktop (U7)."""
    mem = Memory(str(tmp_path), root=tmp_path / "m")
    llm = FakeLLM(
        '{"name": "commit-language", "type": "project", "description": "Commit messages in Chinese"}',  # remember
        "[0]",                                     # recall for the question
        LLMResponse(content="修复：处理空列表"),   # the answer
        "[]",                                      # extraction
    )
    agent = Agent(llm=llm, tools=[], memory=mem)
    rec = mem.remember("这个项目的提交信息都用中文写", llm)
    assert (rec.name, rec.type) == ("commit-language", "project")
    agent.chat("写一条提交信息")
    assert [r.name for r in mem.last_recalled] == ["commit-language"]
    assert mem.forget("commit-language") and mem.records() == []


def test_recall_targets_the_current_message(tmp_path):
    mem = Memory(str(tmp_path), root=tmp_path / "m")
    _seed(mem)
    llm = FakeLLM(
        "[1]", LLMResponse(content="修复：..."), "[]",   # turn 1: commit message
        "[]", LLMResponse(content="list 可变"), "[]",   # turn 2: unrelated question
    )
    agent = Agent(llm=llm, tools=[], memory=mem)
    agent.chat("写一条提交信息")
    agent.chat("list 和 tuple 有什么区别？")

    second_recall = llm.prompts[3]
    context, current = second_recall.split("Current request:\n", 1)
    assert "写一条提交信息" in context and "list 和 tuple" in current.split("Memory catalog")[0]
    assert mem.last_recalled == []


def test_keyword_fallback_ignores_earlier_messages(mem):
    _seed(mem)
    assert mem.recall("list 和 tuple 的区别", FakeLLM(OSError()), context="写一条提交信息") == []


# -- U7: two switches, few memories, and what the model is told ------------------------------


def test_few_memories_all_go_along_without_a_model_call(tmp_path, monkeypatch):
    monkeypatch.setattr(memory_module, "ALL_AT", 4000)
    mem = Memory(str(tmp_path), root=tmp_path / "m")
    mem.user.write(Record("prefers-tabs", "user", "tabs", "用 tab 缩进。"))
    mem.project.write(Record("uses-pnpm", "project", "pnpm", "这个项目用 pnpm，不用 npm。"))
    llm = ScriptedLLM([])  # would raise if asked
    assert [r.name for r in mem.recall("装依赖", llm)] == ["prefers-tabs", "uses-pnpm"]
    first = mem.prompt()
    assert "pnpm" in first and mem.prompt(first) == ""  # what went along once is not sent again


@pytest.mark.parametrize(("user", "project", "stores"), [
    (True, False, {"prefers-tabs": "user"}),
    (False, True, {"prefers-tabs": "project", "uses-pnpm": "project"}),  # learned here, stays here
    (True, True, {"prefers-tabs": "user", "uses-pnpm": "project"}),
])
def test_the_two_switches_decide_where_a_memory_goes(tmp_path, user, project, stores):
    saved = []
    mem = Memory(str(tmp_path), root=tmp_path / "m", user=user, project=project, on_saved=saved.append)
    mem.extract(turn("记住", "好"), FakeLLM(extracted(cand(), cand("uses-pnpm", "project", body="用 pnpm", description="pnpm"))))
    assert {r.name: r.store for r in saved} == stores
    assert {r.name for r in mem.records()} == set(stores)


def test_the_model_is_told_once_whether_it_has_a_memory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(memory_module, "MEMORY_ROOT", tmp_path / "m")
    off = build_agent(monkeypatch)
    assert off.memory is None and "off" in off.memory_status
    on = build_agent(monkeypatch, MINICODER_PROJECT_MEMORY="1")
    assert on.memory.use_project and not on.memory.use_user and "this project" in on.memory_status
    off.llm = ScriptedLLM([LLMResponse(content="a"), LLMResponse(content="b")])
    off.chat("你有没有这个项目的记忆？")
    off.chat("再问一次")
    told = [m for m in off.messages if is_note(m, "memory-status")]
    assert len(told) == 1 and off.messages.index(told[0]) == 1  # right after the first message, at the end


def test_compaction_does_not_turn_generated_text_into_user_memory(mem):
    _seed(mem)
    llm = FakeLLM("[]", "[]")
    agent = Agent(llm=llm, tools=[], memory=mem)
    turn_start = {"role": "user", "content": "use tabs"}
    agent.messages = [
        {"role": "user", "content": agent.context._SUMMARY_MARKER + "\nsynthetic text"},
        {"role": "assistant", "content": agent.context._SUMMARY_ACK},
        {"role": "user", "content": "keep comments", "added": True},
        {"role": "assistant", "content": "done"},
    ]
    agent._recall()
    agent._extract_memories(turn_start)
    assert len(llm.prompts) == 2 and all("synthetic text" not in p for p in llm.prompts)
    assert "keep comments" in llm.prompts[0] and "USER: use tabs" in llm.prompts[1]
