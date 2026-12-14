"""Retrieval-based code search (改造 C): repomap.py and the search_code tool."""

import os
import shutil
import subprocess
import sys
import textwrap

import pytest

from corecoder import Agent, Config, cli
from corecoder import repomap as repomap_module
from corecoder.demo import ScriptedLLM
from corecoder.llm import LLMResponse, ToolCall
from corecoder.permissions import Permission
from corecoder.prompt import system_prompt
from corecoder.repomap import RepoIndex, chunk_file, format_hits, tokenize
from corecoder.tools import ALL_TOOLS
from corecoder.tools.agent import AgentTool
from corecoder.tools.search_code import SearchCodeTool
from corecoder.tools.write import WriteFileTool

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")

CONFIG_PY = textwrap.dedent('''\
    """Configuration loading."""
    import os

    DEFAULT_PATH = "settings.toml"


    def parse_config(path):
        """Parse the settings file into a dict."""
        with open(path) as fh:
            return dict(line.split("=", 1) for line in fh)


    class Settings:
        """Typed view of the parsed settings."""

        timeout = 30

        @classmethod
        def from_file(cls, path):
            return cls(**parse_config(path))

        def reload(self):
            pass
    ''')

SERVER_PY = textwrap.dedent('''\
    from config import parse_config


    def serve(port):
        """Start the HTTP server."""
        settings = parse_config("settings.toml")
        return settings, port
    ''')


def _write(root, rel, text):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    _write(root, "config.py", CONFIG_PY)
    _write(root, "server.py", SERVER_PY)
    _write(root, "docs/notes.md", "\n".join(f"line {i} about deployment" for i in range(130)))
    return root


@pytest.fixture
def git_repo(repo):
    _write(repo, ".gitignore", "ignored.py\nbuild/\n")
    _write(repo, "ignored.py", "def parse_config_secret():\n    return 'parse config'\n")
    _write(repo, "build/gen.py", "def parse_config_generated():\n    pass\n")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    return repo


# --- tokenizer --------------------------------------------------------------------

def test_tokenize_splits_camel_and_snake_case():
    assert tokenize("parseConfigFile") == ["parse", "config", "file", "parseconfigfile"]
    assert tokenize("parse_config") == ["parse", "config", "parse_config"]
    assert tokenize("HTTPServer") == ["http", "server", "httpserver"]
    assert tokenize("_SKIP_DIRS") == ["skip", "dirs", "skip_dirs"]


def test_tokenize_drops_short_words_and_stopwords():
    assert tokenize("def x(self): return a if b else c") == []
    assert tokenize("Load the config") == ["load", "config"]


# --- chunking ------------------------------------------------------------------

def test_python_is_chunked_by_function_class_and_method():
    chunks = {c.name or f"{c.kind}@{c.start}": c for c in chunk_file("pkg/config.py", CONFIG_PY)}

    fn = chunks["parse_config"]
    assert (fn.kind, fn.start, fn.end) == ("function", 7, 10)
    assert fn.signature == "def parse_config(path)"
    assert fn.doc == "Parse the settings file into a dict."

    method = chunks["Settings.from_file"]
    assert method.kind == "method"
    assert method.start == 18  # the decorator line, not the def line (19)
    assert chunks["Settings.reload"].kind == "method"

    cls = chunks["Settings"]
    assert (cls.kind, cls.start, cls.end) == ("class", 13, 23)
    # the class chunk indexes its header only; methods have their own chunks
    assert "timeout" in cls.tf and "reload" not in cls.tf

    # module-level code outside the defs is still searchable
    module = [c for c in chunks.values() if c.kind == "module"]
    assert any("default_path" in c.tf for c in module)


def test_path_terms_are_indexed():
    (chunk,) = [c for c in chunk_file("net/httpServer.py", "def run():\n    pass\n") if c.name == "run"]
    assert {"net", "http", "server"} <= set(chunk.tf)


def test_unparsable_python_and_other_files_use_line_windows():
    broken = "def oops(:\n" + "x = 1\n" * 100
    chunks = chunk_file("broken.py", broken)
    assert {c.kind for c in chunks} == {"window"}

    text = "\n".join(f"word{i}" for i in range(130))
    windows = chunk_file("notes.md", text)
    assert [(c.start, c.end) for c in windows] == [(1, 60), (51, 110), (101, 130)]


# --- BM25 --------------------------------------------------------------------

def test_search_finds_the_function_from_natural_words(repo):
    hits = RepoIndex(str(repo)).search("parse config", top_k=5)
    assert hits[0].chunk.path == "config.py"
    assert hits[0].chunk.name == "parse_config"


def test_exact_identifier_outranks_mere_mentions(repo):
    hits = RepoIndex(str(repo)).search("parse_config", top_k=10)
    names = [h.chunk.name for h in hits]
    assert names[0] == "parse_config"
    # callers are found too, just lower
    assert "serve" in names and "Settings.from_file" in names


def test_rare_terms_weigh_more(repo):
    index = RepoIndex(str(repo))
    index.refresh()
    assert index.idf("deployment") < index.idf("serve")  # 3 doc windows vs 1 function


def test_unknown_or_empty_query_returns_nothing(repo):
    index = RepoIndex(str(repo))
    assert index.search("zzzunknownzzz") == []
    assert index.search("the and of") == []


@needs_git
def test_gitignored_files_are_not_indexed(git_repo):
    index = RepoIndex(str(git_repo))
    files = index.list_files()
    assert "config.py" in files and "docs/notes.md" in files
    assert "ignored.py" not in files and "build/gen.py" not in files
    names = {h.chunk.name for h in index.search("parse config secret generated", top_k=30)}
    assert "parse_config_secret" not in names and "parse_config_generated" not in names


def test_without_git_junk_dirs_are_skipped(repo, monkeypatch):
    _write(repo, "node_modules/lib/index.js", "function parseConfig() {}\n")
    _write(repo, ".venv/lib/site.py", "def parse_config(): pass\n")
    index = RepoIndex(str(repo))
    monkeypatch.setattr(index, "_git_files", lambda: None)
    files = index.list_files()
    assert "config.py" in files
    assert not any(f.startswith(("node_modules/", ".venv/")) for f in files)


def test_binary_and_huge_files_are_skipped(repo, monkeypatch):
    (repo / "blob.bin").write_bytes(b"\x00\x01parse_config\x00")
    monkeypatch.setattr(repomap_module, "MAX_FILE_BYTES", 2000)
    _write(repo, "huge.py", "def parse_config_huge():\n    pass\n" + "# pad\n" * 1000)
    index = RepoIndex(str(repo))
    index.refresh()
    assert "blob.bin" not in index._files and "huge.py" not in index._files


def test_edits_are_visible_on_the_next_search(repo, monkeypatch):
    index = RepoIndex(str(repo))
    assert index.search("rotate_credentials") == []

    calls = []
    real_chunk_file = repomap_module.chunk_file
    monkeypatch.setattr(repomap_module, "chunk_file", lambda p, t: calls.append(p) or real_chunk_file(p, t))
    _write(repo, "server.py", SERVER_PY + "\n\ndef rotate_credentials():\n    pass\n")

    hits = index.search("rotate_credentials")
    assert hits and hits[0].chunk.name == "rotate_credentials"
    assert calls == ["server.py"]  # only the changed file was re-chunked

    (repo / "server.py").unlink()
    assert index.search("rotate_credentials") == []
    assert "server.py" not in index._files


def test_document_frequencies_stay_consistent_after_updates(repo):
    index = RepoIndex(str(repo))
    index.refresh()
    _write(repo, "config.py", CONFIG_PY.replace("parse_config", "load_config"))
    (repo / "docs" / "notes.md").unlink()
    index.refresh()

    fresh = RepoIndex(str(repo))
    fresh.refresh()
    assert index._df == fresh._df
    assert (index._n_chunks, index._total_len) == (fresh._n_chunks, fresh._total_len)


# --- output -------------------------------------------------------------------

def test_format_shows_location_signature_doc_and_preview(repo):
    hits = RepoIndex(str(repo)).search("parse config", top_k=1)
    out = format_hits(hits, "parse config")
    head, *preview = out.splitlines()
    assert head == 'config.py:7-10  def parse_config(path)   "Parse the settings file into a dict."'
    assert preview[0] == "       7 | def parse_config(path):"
    assert all(" | " in line for line in preview)


def test_format_caps_total_length(repo):
    hits = RepoIndex(str(repo)).search("deployment line", top_k=3)
    out = format_hits(hits, "deployment line", max_chars=200)
    assert "more results cut" in out
    assert len(out) < 600  # the first block always fits, the rest is cut


def test_no_results_message_suggests_alternatives():
    assert "grep" in format_hits([], "上下文压缩")


# --- the tool ---------------------------------------------------------------

def test_search_code_tool(repo):
    tool = SearchCodeTool(RepoIndex(str(repo)))
    out = tool.execute(query="parse config", top_k=1)
    assert out.startswith("config.py:7-10")
    assert tool.execute(query="  ") == "Error: query is empty"
    assert tool.execute(query="parse", top_k=999).count("\n") > 0  # clamped, not an error


def test_search_code_tool_builds_an_index_lazily(repo, monkeypatch):
    monkeypatch.chdir(repo)
    tool = SearchCodeTool()
    assert "parse_config" in tool.execute(query="parse config")
    assert tool.index is not None and tool.index.root == os.path.realpath(repo)


def test_search_code_is_read_only():
    assert "search_code" in Permission.READ_ONLY
    assert "search_code" not in {t.name for t in ALL_TOOLS}  # opt-in only


def test_search_code_runs_in_plan_mode(repo):
    agent = Agent(
        llm=ScriptedLLM([
            LLMResponse(tool_calls=[ToolCall(id="s1", name="search_code", arguments={"query": "parse config"})]),
            LLMResponse(content="plan"),
        ]),
        tools=[SearchCodeTool(RepoIndex(str(repo))), WriteFileTool()],
        permission=Permission(),  # nobody to ask: only read-only tools may run
    )
    agent.plan_mode = True
    assert agent.chat("where is config parsed?") == "plan"
    result = agent.messages[2]
    assert result["tool_call_id"] == "s1"
    assert result["content"].startswith("config.py:7-10")


def test_research_subagent_keeps_search_code_and_shares_the_index(repo):
    search = SearchCodeTool(RepoIndex(str(repo)))
    parent = Agent(llm=ScriptedLLM([]), tools=[search, WriteFileTool(), AgentTool()])
    agent_tool = next(t for t in parent.tools if t.name == "agent")

    child = agent_tool._new_subagent(mode="research")

    names = [t.name for t in child.tools]
    assert names == ["search_code"]
    assert child.tools[0].index is search.index


# --- repository map --------------------------------------------------------------

def test_repo_map_lists_top_level_symbols(repo):
    text = RepoIndex(str(repo)).repo_map()
    assert text.splitlines() == [
        "config.py",
        "  def parse_config(path)",
        "  class Settings: from_file, reload",
        "server.py",
        "  def serve(port)",
    ]


def test_repo_map_is_cut_to_the_token_budget(repo):
    for i in range(30):
        _write(repo, f"pkg/mod{i:02}.py", f"def function_number_{i}(alpha, beta, gamma):\n    pass\n")
    text = RepoIndex(str(repo)).repo_map(max_tokens=60)
    assert text.splitlines()[0] == "config.py"
    assert text.splitlines()[-1].startswith("... (") and "more files" in text
    assert "pkg/mod29.py" not in text


def test_system_prompt_unchanged_without_repo_map():
    tools = ALL_TOOLS
    assert system_prompt(tools) == system_prompt(tools, repo_map=None) == system_prompt(tools, repo_map="")
    assert "# Repository map" not in system_prompt(tools)


def test_system_prompt_appends_repo_map():
    prompt = system_prompt(ALL_TOOLS, repo_map="config.py\n  def parse_config(path)")
    assert "# Repository map" in prompt
    assert "  def parse_config(path)" in prompt
    assert Agent(llm=ScriptedLLM([]), tools=[], repo_map="x.py")._full_messages()[0]["content"].endswith("x.py\n```\n")


# --- config and CLI ------------------------------------------------------------

def test_config_flags(monkeypatch):
    assert (Config.from_env().code_search, Config.from_env().repo_map) == (False, False)
    monkeypatch.setenv("CORECODER_CODE_SEARCH", "1")
    monkeypatch.setenv("CORECODER_REPO_MAP", "true")
    config = Config.from_env()
    assert (config.code_search, config.repo_map) == (True, True)


def _run_main(monkeypatch, repo, **env):
    monkeypatch.chdir(repo)
    monkeypatch.setenv("CORECODER_API_KEY", "test-key")
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sys, "argv", ["corecoder", "-p", "hi"])
    monkeypatch.setattr(cli, "load_mcp_tools", list)
    captured = {}
    monkeypatch.setattr(cli, "_run_once", lambda agent, prompt: captured.setdefault("agent", agent))
    cli.main()
    return captured["agent"]


def test_cli_default_has_no_search_and_no_map(monkeypatch, repo):
    agent = _run_main(monkeypatch, repo)
    assert "search_code" not in agent._tool_by_name
    assert "# Repository map" not in agent._system


def test_cli_adds_search_code_and_repo_map(monkeypatch, repo):
    agent = _run_main(monkeypatch, repo, CORECODER_CODE_SEARCH="1", CORECODER_REPO_MAP="1")
    names = [t.name for t in agent.tools]
    assert names == [t.name for t in ALL_TOOLS] + ["search_code"]
    assert "  def parse_config(path)" in agent._system
    # one shared index
    assert agent._tool_by_name["search_code"].index.root == os.path.realpath(repo)


def test_cli_repo_map_alone_adds_no_tool(monkeypatch, repo):
    agent = _run_main(monkeypatch, repo, CORECODER_REPO_MAP="1")
    assert "search_code" not in agent._tool_by_name
    assert "# Repository map" in agent._system
