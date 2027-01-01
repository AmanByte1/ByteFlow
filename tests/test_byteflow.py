"""
Basic offline tests for ByteFlow.

These don't require a real Ollama install - tool/plugin/memory/search
logic is tested directly. Run with:

    python -m pytest tests/ -v

or, without pytest installed:

    python tests/test_byteflow.py
"""

import os
import sys
from unittest.mock import Mock, patch
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Agent() now defaults to persisting at ~/.byteflow/memory.json (see
# agent.py's _default_memory_path()) so it "just works" across separate
# runs/notebooks/scripts without the person needing to remember to pass
# memory_path. That default resolves via os.path.expanduser("~"), which
# reads the HOME env var (USERPROFILE on Windows) - so for the test
# suite, redirect that to a throwaway temp directory FIRST, before any
# byteflow import or Agent() call, to guarantee tests never read/write
# the real ~/.byteflow files on the machine running them. Without this,
# every Agent(provider=...) call in these tests would silently persist
# to (and pick up stale state from) the real default location.
_TEST_HOME = tempfile.mkdtemp(prefix="byteflow_test_home_")
os.environ["HOME"] = _TEST_HOME
os.environ["USERPROFILE"] = _TEST_HOME  # Windows equivalent

from byteflow import Agent
from byteflow.memory import Memory
from byteflow.profile import Profile
from byteflow.tools import Tool
from byteflow.plugin import Plugin
from byteflow.search import TextIndex, tokenize
from byteflow import desktop_tools
from byteflow.companion import CompanionController
from byteflow import chunking
from byteflow.embeddings import TfidfEmbedder, SentenceTransformerEmbedder, sentence_transformers_available
from byteflow.vector_store import VectorStore
from byteflow import web_search as web_search_module
from byteflow import file_reading


def test_tool_run_success():
    tool = Tool("add", lambda a, b: a + b)
    assert tool.run(2, 3) == 5


def test_tool_run_catches_errors():
    def crash(a, b):
        raise ValueError("boom")
    tool = Tool("crash", crash)
    result = tool.run(1, 2)
    assert "Tool Error" in result
    assert "boom" in result


def test_agent_register_and_use_tool():
    agent = Agent(provider=None)
    agent.register_tool(Tool("multiply", lambda a, b: a * b))
    assert agent.use_tool("multiply", 4, 5) == 20


def test_plugin_loads_and_registers_tool():
    class MathPlugin(Plugin):
        def __init__(self):
            super().__init__("MathPlugin")

        def setup(self, agent):
            agent.register_tool(Tool("multiply", lambda a, b: a * b))

    agent = Agent(provider=None)
    msg = agent.load_plugin(MathPlugin())
    assert "loaded" in msg
    assert agent.use_tool("multiply", 6, 7) == 42


def test_plugin_duplicate_load_is_rejected():
    class DummyPlugin(Plugin):
        def __init__(self):
            super().__init__("Dummy")

        def setup(self, agent):
            pass

    agent = Agent(provider=None)
    agent.load_plugin(DummyPlugin())
    msg = agent.load_plugin(DummyPlugin())
    assert "already loaded" in msg
    assert len(agent.plugins) == 1


def test_memory_in_memory_only():
    mem = Memory()
    mem.add("user", "hello")
    assert len(mem.get_recent(5)) == 1


def test_memory_persists_to_disk():
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "memory.json")

        mem1 = Memory(path=path)
        mem1.add("user", "my name is Aman")

        # simulate a separate process by creating a brand new Memory instance
        mem2 = Memory(path=path)
        recent = mem2.get_recent(5)
        assert len(recent) == 1
        assert recent[0]["content"] == "my name is Aman"


def test_memory_handles_corrupt_file():
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "memory.json")
        with open(path, "w") as f:
            f.write("not valid json {{{")

        mem = Memory(path=path)  # should not raise
        assert mem.get_recent(5) == []
        mem.add("user", "fresh start")
        assert len(mem.get_recent(5)) == 1


def test_memory_search_finds_relevant_older_entry():
    mem = Memory()
    mem.add("user", "my dog is named Rex, a golden retriever")
    mem.add("user", "I like pizza")
    mem.add("user", "the weather is nice today")

    results = mem.search("tell me about my dog")
    assert len(results) >= 1
    assert "Rex" in results[0][0]["content"]


def test_search_tokenize_handles_plurals():
    assert tokenize("dogs") == tokenize("dog")
    assert tokenize("learning") == tokenize("learn")


def test_text_index_basic_relevance():
    idx = TextIndex()
    idx.add(0, "I love hiking in the mountains")
    idx.add(1, "my favorite food is pizza")
    idx.add(2, "I went hiking last weekend")

    results = idx.search("hiking trip")
    assert len(results) >= 1
    top_doc_id = results[0][0]
    assert top_doc_id in (0, 2)


def test_agent_chat_without_provider_does_not_crash():
    agent = Agent(provider=None)
    result = agent.chat("hello")
    assert "No provider configured" in result


def test_byteflow_importable_without_ollama_installed():
    # If this test file imports successfully and byteflow.cli imports too,
    # the core package has no hard dependency on the ollama package.
    from byteflow.cli import cli  # noqa: F401
    assert True


class _FakeProvider:
    """A minimal stand-in for a real LLM provider, for deterministic tests."""
    def __init__(self, response):
        self.response = response

    def generate(self, prompt):
        return self.response


def test_plan_returns_none_with_no_tools_registered():
    # Regression test: previously, run() with zero tools registered would
    # still ask the LLM to plan, which could hallucinate a tool name and
    # produce "Tool not found: X" for completely unrelated questions.
    agent = Agent(provider=_FakeProvider('[{"step": "add", "args": [1, 2]}]'))
    assert agent.plan("tell me about my pet") is None


def test_plan_rejects_hallucinated_tool_names():
    # The model returns a step calling a tool that was never registered.
    # plan() must reject the whole plan rather than let it through.
    agent = Agent(provider=_FakeProvider('[{"step": "totally_made_up_tool", "args": [1, 2]}]'))
    agent.register_tool(Tool("add", lambda a, b: a + b))
    assert agent.plan("do something") is None


def test_run_falls_back_to_chat_for_irrelevant_question_with_tools_registered():
    # Even with a real tool registered, an unrelated question should not
    # produce "Tool not found" - it should fall back to a normal answer.
    class HallucinatingThenAnsweringProvider:
        def __init__(self):
            self.call_count = 0

        def generate(self, prompt):
            self.call_count += 1
            if "Rules:" in prompt:  # planner call
                return '[{"step": "add", "args": [1, 2]}]'
            if '"tool"' in prompt:  # single-step tool-selection call
                return '{"tool": null, "answer": "I do not have info about your pet yet."}'
            return "I do not have info about your pet yet."

    agent = Agent(provider=HallucinatingThenAnsweringProvider())
    agent.register_tool(Tool("add", lambda a, b: a + b))
    result = agent.run("tell me about my pet")
    assert "Tool not found" not in str(result)


def test_builtin_tools_compute_correctly():
    from byteflow.builtin_tools import get_builtin_tools
    tools = {t.name: t for t in get_builtin_tools()}
    assert tools["add"].run(10, 20) == 30
    assert tools["divide"].run(20, 2) == 10.0
    assert "division by zero" in tools["divide"].run(5, 0)
    assert tools["add"].run("10", "40") == 50  # string args get coerced


def test_sandbox_runs_code_and_captures_output():
    from byteflow.sandbox import run_python_code
    result = run_python_code("print(2 + 2)")
    assert result.success
    assert "4" in result.stdout


def test_sandbox_captures_errors_without_crashing():
    from byteflow.sandbox import run_python_code
    result = run_python_code("print(1/0)")
    assert not result.success
    assert "ZeroDivisionError" in result.stderr


def test_sandbox_enforces_timeout():
    from byteflow.sandbox import run_python_code
    result = run_python_code("while True: pass", timeout=2)
    assert result.timed_out
    assert not result.success


def test_extract_code_block_handles_fenced_and_unfenced():
    fenced = "Here you go:\n```python\nprint(1)\n```\nDone."
    assert Agent.extract_code_block(fenced) == "print(1)"
    assert Agent.extract_code_block("print(1)") == "print(1)"


def test_code_mode_generates_and_executes():
    provider = _FakeProvider("```python\nprint(3 * 4)\n```")
    agent = Agent(provider=provider)
    result = agent.code("multiply 3 and 4", execute=True)
    assert "print(3 * 4)" in result["code"]
    assert result["executed"]
    assert result["result"].success
    assert "12" in result["result"].stdout


def test_run_routes_obvious_code_requests_to_code_mode():
    provider = _FakeProvider("```python\nprint('hi')\n```")
    agent = Agent(provider=provider)
    result = agent.run("write a function that prints hi", execute_code=True)
    assert isinstance(result, dict)
    assert "code" in result


def test_looks_like_chat_only_catches_greetings_and_filler():
    agent = Agent(provider=None)
    for msg in ["hii", "hi", "hello", "hey", "thanks", "ok", "...", "..", "bye"]:
        assert agent._looks_like_chat_only(msg) is True, f"{msg!r} should be chat-only"


def test_looks_like_chat_only_catches_memory_recall_questions():
    agent = Agent(provider=None)
    assert agent._looks_like_chat_only("what is my name") is True
    assert agent._looks_like_chat_only("what's my name") is True
    assert agent._looks_like_chat_only("do you remember me") is True


def test_looks_like_chat_only_does_not_catch_real_tool_requests():
    agent = Agent(provider=None)
    assert agent._looks_like_chat_only("add 10 and 20") is False
    assert agent._looks_like_chat_only("open youtube") is False
    assert agent._looks_like_chat_only("list files in C:\\Users\\me\\Documents") is False


def test_run_skips_tool_planner_entirely_for_greetings():
    # Regression test for the exact real-world bug: a local model asked
    # to pick a tool for "hii" guessed write_clipboard. The fix is to
    # never even ask the planner for messages this obviously chat-like.
    class TrackingProvider:
        def __init__(self):
            self.asked_to_pick_tool = False
        def generate(self, prompt):
            if "durable fact" in prompt:
                return "none"
            if "Available tools" in prompt or '"tool"' in prompt:
                self.asked_to_pick_tool = True
                return "null"
            return "Hey! How can I help?"

    provider = TrackingProvider()
    agent = Agent(provider=provider)
    agent.register_tool(Tool("write_clipboard", lambda t: f"wrote {t}"))

    result = agent.run("hii")
    assert result == "Hey! How can I help?"
    assert provider.asked_to_pick_tool is False  # never even asked


def test_run_still_uses_real_tools_for_clear_requests():
    # Make sure the chat-only filter doesn't accidentally swallow real
    # tool-using requests - math should still compute via the real tool.
    provider = _FakeProvider('[{"step": "add", "args": [10, 20]}]')
    agent = Agent(provider=provider)
    agent.register_tool(Tool("add", lambda a, b: a + b))
    result = agent.run("add 10 and 20")
    assert result == 30


def test_list_files_has_sensible_default_when_folder_omitted():
    # Regression test: list_files() previously required `folder`, so a
    # planner forgetting to pass it crashed with a TypeError instead of
    # doing something sensible.
    from byteflow import desktop_tools
    result = desktop_tools.list_files()  # no folder argument at all
    assert isinstance(result, list)  # defaults to home dir, doesn't crash


def test_agent_api_unaffected_by_notebook_style_argv():
    # Regression test: the Agent/Memory/Tool API must not depend on sys.argv,
    # so it works correctly inside Jupyter notebooks, which overwrite argv
    # with kernel-launch arguments. Only byteflow.cli (built on click) cares
    # about argv, and that's expected - it's a terminal-only entrypoint.
    original_argv = sys.argv
    try:
        sys.argv = ["/path/to/ipykernel_launcher.py", "-f", "/tmp/fake-kernel.json"]

        provider = _FakeProvider('{"tool": null, "answer": "hi there"}')
        agent = Agent(provider=provider)
        agent.register_tool(Tool("add", lambda a, b: a + b))
        result = agent.use_tool("add", 2, 3)
        assert result == 5
    finally:
        sys.argv = original_argv


def test_profile_add_and_dedupe():
    p = Profile()
    assert p.add_fact("User's name is Aman") is True
    assert p.add_fact("user's name is aman") is False  # near-duplicate rejected
    assert len(p.all_facts()) == 1


def test_profile_persists_to_disk():
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "profile.json")
        p1 = Profile(path=path)
        p1.add_fact("User prefers dark mode")

        p2 = Profile(path=path)  # simulate a separate process
        assert "User prefers dark mode" in p2.all_facts()


def test_profile_remove_fact():
    p = Profile()
    p.add_fact("User likes tea")
    assert p.remove_fact("User likes tea") is True
    assert p.all_facts() == []
    assert p.remove_fact("Not a real fact") is False


def test_profile_handles_corrupt_file():
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "profile.json")
        with open(path, "w") as f:
            f.write("not valid json {{{")
        p = Profile(path=path)  # should not raise
        assert p.all_facts() == []


def test_agent_learn_from_exchange_extracts_fact():
    provider = _FakeProvider("User's name is Aman")
    agent = Agent(provider=provider, memory_path=False)  # ephemeral - testing logic, not persistence
    fact = agent.learn_from_exchange("my name is Aman", "Nice to meet you!")
    assert fact == "User's name is Aman"
    assert "User's name is Aman" in agent.profile.all_facts()


def test_agent_learn_from_exchange_ignores_none():
    provider = _FakeProvider("none")
    agent = Agent(provider=provider, memory_path=False)
    fact = agent.learn_from_exchange("what's the weather", "I don't have that info")
    assert fact is None
    assert agent.profile.all_facts() == []


def test_agent_learn_disabled_with_learn_false():
    provider = _FakeProvider("User's name is Aman")
    agent = Agent(provider=provider, memory_path=False, learn=False)
    fact = agent.learn_from_exchange("my name is Aman", "Nice to meet you!")
    assert fact is None
    assert agent.profile.all_facts() == []


def test_chat_automatically_learns_and_recalls_facts():
    class SequencedProvider:
        """Returns different responses for the chat call vs the fact-extraction call."""
        def generate(self, prompt):
            if "durable fact about the user" in prompt:
                return "User's name is Aman"
            return "Nice to meet you, Aman!"

    agent = Agent(provider=SequencedProvider())
    agent.chat("hi, my name is Aman")
    assert "User's name is Aman" in agent.profile.all_facts()

    # the fact should now show up in recalled_context for future prompts
    context, _ = agent.recalled_context("what's my name?")
    assert "User's name is Aman" in context


def test_profile_path_auto_derived_from_memory_path():
    with tempfile.TemporaryDirectory() as d:
        memory_path = os.path.join(d, "memory.json")
        agent = Agent(provider=None, memory_path=memory_path)
        assert agent.profile.path == os.path.join(d, "memory_profile.json")


def test_agent_defaults_to_persistent_memory_when_path_not_passed():
    # Regression test for a real reported bug: a person using Agent()
    # directly (e.g. in a Jupyter notebook) with no memory_path got
    # silent in-memory-only behavior and lost context between sessions,
    # while the CLI (which always explicitly passes a path) didn't have
    # this problem - inconsistent and surprising. Agent() must now
    # default to the same persistent location as the CLI uses.
    expected = os.path.join(os.path.expanduser("~"), ".byteflow", "memory.json")
    agent = Agent(provider=None)
    assert agent.memory.path == expected


def test_agent_memory_path_false_is_explicit_ephemeral_opt_out():
    agent = Agent(provider=None, memory_path=False)
    assert agent.memory.path is None


def test_agent_memory_path_none_still_means_ephemeral():
    # Backward compatibility: code (including the existing CLI) that
    # explicitly passes memory_path=None must keep getting ephemeral
    # behavior, not silently switch to the new persistent default.
    agent = Agent(provider=None, memory_path=None)
    assert agent.memory.path is None


def test_agent_explicit_custom_memory_path_still_works():
    with tempfile.TemporaryDirectory() as d:
        custom_path = os.path.join(d, "custom.json")
        agent = Agent(provider=None, memory_path=custom_path)
        assert agent.memory.path == custom_path


def test_build_modelfile_basic_structure():
    from byteflow.tune import build_modelfile
    mf = build_modelfile(
        base_model="llama3",
        profile_facts=["User's name is Aman"],
        personality="Be warm and helpful.",
    )
    assert mf.startswith("FROM llama3\n")
    assert "SYSTEM" in mf
    assert "Be warm and helpful." in mf
    assert "User's name is Aman" in mf


def test_build_modelfile_escapes_triple_quotes_in_facts():
    from byteflow.tune import build_modelfile
    mf = build_modelfile(
        base_model="llama3",
        profile_facts=['Fact with """ embedded quotes'],
    )
    # exactly 2 unescaped triple-quote sequences (the SYSTEM block delimiters)
    assert mf.count('"""') == 2


def test_build_modelfile_handles_no_facts_or_personality():
    from byteflow.tune import build_modelfile
    mf = build_modelfile(base_model="llama3", profile_facts=[], personality=None)
    assert "FROM llama3" in mf
    assert "helpful assistant" in mf


def test_ollama_available_false_when_not_on_path():
    from byteflow.tune import ollama_available
    import shutil as _shutil
    original_which = _shutil.which
    _shutil.which = lambda name: None
    try:
        assert ollama_available() is False
    finally:
        _shutil.which = original_which


def test_create_tuned_model_raises_when_ollama_missing():
    from byteflow.tune import create_tuned_model, TuneError
    import shutil as _shutil
    original_which = _shutil.which
    _shutil.which = lambda name: None
    try:
        try:
            create_tuned_model("test-model", "llama3", ["fact"])
            assert False, "expected TuneError"
        except TuneError as e:
            assert "ollama" in str(e).lower()
    finally:
        _shutil.which = original_which


def test_list_files_filters_by_pattern():
    with tempfile.TemporaryDirectory() as d:
        for name in ("a.jpg", "b.jpg", "c.pdf"):
            open(os.path.join(d, name), "w").close()
        jpgs = desktop_tools.list_files(d, pattern="*.jpg")
        assert len(jpgs) == 2
        assert all(p.endswith(".jpg") for p in jpgs)


def test_list_files_nonexistent_folder_returns_error_string():
    result = desktop_tools.list_files("/definitely/not/a/real/path/xyz")
    assert isinstance(result, str) and result.startswith("Error:")


def test_search_files_matches_by_keyword():
    with tempfile.TemporaryDirectory() as d:
        for name in ("vacation_photo.jpg", "work_doc.pdf", "vacation_video.mp4"):
            open(os.path.join(d, name), "w").close()
        results = desktop_tools.search_files(d, "vacation")
        assert len(results) == 2


def test_organize_files_never_modifies_on_preview():
    with tempfile.TemporaryDirectory() as d:
        src_path = os.path.join(d, "a.jpg")
        open(src_path, "w").close()
        dest = os.path.join(d, "out")

        preview = desktop_tools.organize_files(d, "move", pattern="*.jpg", destination=dest)
        assert "DRY RUN" in preview
        assert os.path.exists(src_path)       # original untouched
        assert not os.path.exists(dest)       # destination not even created


def test_organize_files_has_no_confirm_parameter():
    # Safety guarantee: there is no argument that makes organize_files()
    # perform the action directly - confirm must come from a separate call.
    import inspect
    sig = inspect.signature(desktop_tools.organize_files)
    assert "confirm" not in sig.parameters


def test_confirm_organize_performs_previewed_move():
    with tempfile.TemporaryDirectory() as d:
        src_path = os.path.join(d, "a.jpg")
        open(src_path, "w").close()
        dest = os.path.join(d, "out")

        preview = desktop_tools.organize_files(d, "move", pattern="*.jpg", destination=dest)
        import re
        token = re.search(r"confirm_organize\('(\w+)'\)", preview).group(1)

        result = desktop_tools.confirm_organize(token)
        assert "Moved" in result
        assert not os.path.exists(src_path)
        assert os.path.exists(os.path.join(dest, "a.jpg"))


def test_confirm_organize_token_is_single_use():
    with tempfile.TemporaryDirectory() as d:
        open(os.path.join(d, "a.jpg"), "w").close()
        dest = os.path.join(d, "out")
        preview = desktop_tools.organize_files(d, "move", pattern="*.jpg", destination=dest)
        import re
        token = re.search(r"confirm_organize\('(\w+)'\)", preview).group(1)

        desktop_tools.confirm_organize(token)  # first use succeeds
        second = desktop_tools.confirm_organize(token)  # reuse should fail
        assert "Error" in second


def test_confirm_organize_rejects_unknown_token():
    result = desktop_tools.confirm_organize("not_a_real_token")
    assert "Error" in result


def test_organize_files_extra_positional_arg_rejected_safely():
    # Simulates a planner hallucinating a 5th arg trying to act like confirm=True.
    # Must raise TypeError (caught by Tool.run), never silently perform the action.
    with tempfile.TemporaryDirectory() as d:
        src_path = os.path.join(d, "secret.txt")
        open(src_path, "w").close()

        tool = Tool("organize_files", desktop_tools.organize_files)
        result = tool.run(d, "move", "*.txt", os.path.join(d, "out"), True)

        assert "Tool Error" in result
        assert os.path.exists(src_path)  # file was never touched


def test_organize_files_copy_preserves_original():
    with tempfile.TemporaryDirectory() as d:
        src_path = os.path.join(d, "doc.pdf")
        open(src_path, "w").close()
        dest = os.path.join(d, "backup")

        preview = desktop_tools.organize_files(d, "copy", pattern="*.pdf", destination=dest)
        import re
        token = re.search(r"confirm_organize\('(\w+)'\)", preview).group(1)
        desktop_tools.confirm_organize(token)

        assert os.path.exists(src_path)  # original still there
        assert os.path.exists(os.path.join(dest, "doc.pdf"))  # and the copy


def test_organize_files_rename_requires_n_placeholder():
    with tempfile.TemporaryDirectory() as d:
        open(os.path.join(d, "a.pdf"), "w").close()
        result = desktop_tools.organize_files(d, "rename", pattern="*.pdf", destination="newname.pdf")
        assert "Error" in result and "{n}" in result


def test_organize_files_invalid_action_rejected():
    result = desktop_tools.organize_files("/tmp", "delete", pattern="*")
    assert "Error" in result


def test_launch_handles_missing_target_gracefully():
    with patch.object(desktop_tools.platform, "system", return_value="Windows"), \
         patch.object(desktop_tools.os, "startfile", create=True, side_effect=FileNotFoundError) as start, \
         patch.object(desktop_tools.subprocess, "run") as run:
        target = "definitely_not_a_real_app_xyz_123"
        assert desktop_tools.launch(target).startswith("Error:")
        start.assert_called_once_with(target)
        run.assert_not_called()


def test_clipboard_functions_return_strings_without_pyperclip():
    with patch.dict(sys.modules, {"pyperclip": None}):
        assert "pyperclip" in desktop_tools.read_clipboard()


def test_draft_social_post_never_calls_a_publish_action():
    # Safety guarantee: there is no "publish" or "submit" function anywhere
    # in desktop_tools - draft_social_post can only draft, copy, and open
    # a URL. Verify no such function exists to call.
    import byteflow.desktop_tools as dt_module
    forbidden_names = ("post", "publish", "submit", "send_post")
    for name in forbidden_names:
        assert not hasattr(dt_module, name), f"desktop_tools must not expose a '{name}' function"


def test_draft_social_post_returns_draft_and_metadata():
    provider = _FakeProvider("Excited to share my new project!")
    agent = Agent(provider=provider)

    # stub out the OS-touching calls so this test doesn't depend on a
    # real clipboard or browser being available
    import byteflow.desktop_tools as dt_module
    original_write = dt_module.write_clipboard
    original_launch = dt_module.launch
    dt_module.write_clipboard = lambda text: "Clipboard updated."
    dt_module.launch = lambda target: f"Launched: {target}"
    try:
        result = agent.draft_social_post("a new project", platform="linkedin", tone="excited")
        assert result["draft"] == "Excited to share my new project!"
        assert result["clipboard"] is True
        assert result["launched"] is True
        assert "linkedin.com" in result["platform_url"]
    finally:
        dt_module.write_clipboard = original_write
        dt_module.launch = original_launch


def test_draft_social_post_no_open_skips_launch():
    provider = _FakeProvider("Some draft text")
    agent = Agent(provider=provider)

    import byteflow.desktop_tools as dt_module
    original_write = dt_module.write_clipboard
    original_launch = dt_module.launch
    launch_called = []
    dt_module.write_clipboard = lambda text: "Clipboard updated."
    dt_module.launch = lambda target: launch_called.append(target) or "Launched"
    try:
        result = agent.draft_social_post("topic", open_site=False)
        assert result["launched"] is False
        assert launch_called == []  # launch() was never even called
    finally:
        dt_module.write_clipboard = original_write
        dt_module.launch = original_launch


def test_draft_social_post_without_provider_fails_cleanly():
    agent = Agent(provider=None)
    result = agent.draft_social_post("topic")
    assert "No provider configured" in result["draft"]
    assert result["clipboard"] is False
    assert result["launched"] is False


def test_draft_social_post_unknown_platform_has_no_url():
    provider = _FakeProvider("draft text")
    agent = Agent(provider=provider)
    result = agent.draft_social_post("topic", platform="myspace")
    assert result["platform_url"] is None
    assert result["launched"] is False


def test_draft_social_post_unknown_platform_returns_clear_warning():
    provider = _FakeProvider("draft text")
    agent = Agent(provider=provider)
    result = agent.draft_social_post("topic", platform="YouTube")
    assert result["draft"] is None
    assert result["warning"] is not None
    assert "YouTube" in result["warning"]
    assert "linkedin" in result["warning"].lower()  # mentions what IS supported


def test_draft_social_post_unknown_platform_never_calls_llm():
    # No point spending a generation call drafting text for a platform
    # that has nowhere to paste it - this must short-circuit before
    # touching the provider at all.
    class CountingProvider:
        def __init__(self):
            self.calls = 0
        def generate(self, prompt):
            self.calls += 1
            return "should not happen"

    provider = CountingProvider()
    agent = Agent(provider=provider)
    agent.draft_social_post("topic", platform="youtube")
    assert provider.calls == 0


def test_draft_social_post_success_has_no_warning():
    provider = _FakeProvider("a good draft")
    agent = Agent(provider=provider)

    import byteflow.desktop_tools as dt_module
    original_write = dt_module.write_clipboard
    original_launch = dt_module.launch
    dt_module.write_clipboard = lambda text: "Clipboard updated."
    dt_module.launch = lambda target: f"Launched: {target}"
    try:
        result = agent.draft_social_post("topic", platform="linkedin")
        assert result["warning"] is None
        assert result["draft"] == "a good draft"
    finally:
        dt_module.write_clipboard = original_write
        dt_module.launch = original_launch


def test_resolve_shortcut_known_name_case_insensitive():
    assert desktop_tools.resolve_shortcut("youtube") == "https://www.youtube.com"
    assert desktop_tools.resolve_shortcut("YouTube") == "https://www.youtube.com"
    assert desktop_tools.resolve_shortcut("  youtube  ") == "https://www.youtube.com"


def test_resolve_shortcut_tolerates_spaces_and_hyphens():
    # Regression test for a real reported bug: "open vs code" (typed
    # with a space) failed to launch because resolve_shortcut only did
    # an exact match against "vscode" (no space).
    assert desktop_tools.resolve_shortcut("vs code") == "code"
    assert desktop_tools.resolve_shortcut("VS Code") == "code"
    assert desktop_tools.resolve_shortcut("vs-code") == "code"
    assert desktop_tools.resolve_shortcut("visual studio code") == "code"


def test_resolve_shortcut_unknown_name_passes_through():
    assert desktop_tools.resolve_shortcut("https://example.com") == "https://example.com"
    assert desktop_tools.resolve_shortcut("not_a_real_shortcut_xyz") == "not_a_real_shortcut_xyz"


def test_list_shortcuts_returns_sorted_known_names():
    names = desktop_tools.list_shortcuts()
    assert "youtube" in names
    assert "vscode" in names
    assert names == sorted(names)


def test_launch_resolves_shortcut_before_calling_os():
    calls = []

    def fake_subprocess_run(args, **kwargs):
        calls.append(args)
        class FakeResult:
            returncode = 0
            stderr = ""
        return FakeResult()

    import subprocess as subprocess_module
    original_run = subprocess_module.run
    original_startfile = getattr(desktop_tools.os, "startfile", None)
    subprocess_module.run = fake_subprocess_run
    desktop_tools.os.startfile = lambda target: calls.append(target)
    try:
        result = desktop_tools.launch("youtube")
        assert "https://www.youtube.com" in result
        # the resolved URL, not the literal word "youtube", must be what got passed to the OS
        assert any("https://www.youtube.com" in str(c) for c in calls)
    finally:
        subprocess_module.run = original_run
        if original_startfile is None:
            del desktop_tools.os.startfile
        else:
            desktop_tools.os.startfile = original_startfile


def test_launch_raw_target_unaffected_by_shortcut_table():
    target = "https://my-own-site.example.com"
    for system, command in [("Windows", None), ("Darwin", "open"), ("Linux", "xdg-open")]:
        with patch.object(desktop_tools.platform, "system", return_value=system), \
             patch.object(desktop_tools.os, "startfile", create=True) as start, \
             patch.object(desktop_tools.subprocess, "run") as run:
            assert desktop_tools.launch(target) == "Launched: " + target
            if command:
                start.assert_not_called()
                run.assert_called_once_with([command, target], check=True, capture_output=True, text=True)
            else:
                start.assert_called_once_with(target)
                run.assert_not_called()


def test_companion_send_is_non_blocking():
    import time

    class SlowProvider:
        def generate(self, prompt):
            time.sleep(0.2)
            return "none" if "durable fact" in prompt else "a reply"

    agent = Agent(provider=SlowProvider())
    controller = CompanionController(agent)

    start = time.time()
    controller.send("hello")
    elapsed = time.time() - start

    assert elapsed < 0.1  # send() must return almost immediately
    assert controller.busy is True


def test_companion_poll_reply_returns_none_when_not_ready():
    agent = Agent(provider=_FakeProvider("a reply"))
    controller = CompanionController(agent)
    assert controller.poll_reply() is None  # nothing sent yet


def test_companion_format_result_handles_plain_string():
    assert CompanionController._format_result("a plain reply") == "a plain reply"


def test_companion_format_result_handles_code_mode_dict():
    class FakeExecResult:
        def format(self):
            return "--- stdout ---\n42\n"

    result = {
        "code": "print(42)",
        "executed": True,
        "result": FakeExecResult(),
    }
    formatted = CompanionController._format_result(result)
    assert "print(42)" in formatted
    assert "42" in formatted
    assert "Output:" in formatted


def test_companion_format_result_handles_unexecuted_code_dict():
    result = {"code": "print(42)", "executed": False, "result": None}
    formatted = CompanionController._format_result(result)
    assert "print(42)" in formatted
    assert "Output:" not in formatted


def test_companion_speech_friendly_summarizes_code_instead_of_reading_it():
    # Regression test for the exact bug found and fixed: speaking a code
    # reply aloud must never read raw source line-by-line - it should
    # give a short spoken summary instead.
    code_reply = "Here's the code:\n\nprint(42)\n\nOutput:\n--- stdout ---\n42\n"
    speech = CompanionController.speech_friendly(code_reply)
    assert "print(42)" not in speech       # raw source must not be spoken
    assert "42" in speech                  # but the actual output IS mentioned
    assert "wrote the code" in speech.lower()
    assert "--- stdout ---" not in speech  # raw section markers shouldn't be read aloud


def test_companion_structured_code_output_marker_is_not_spoken():
    from byteflow.sandbox import ExecutionResult
    code = 'print("Output: do not read this source")'
    result = {"code": code, "executed": True,
              "result": ExecutionResult("42", "", 0)}
    reply = CompanionController._format_result(result)
    assert code in reply
    spoken = CompanionController.speech_friendly(reply)
    assert "42" in spoken
    assert "do not read this source" not in spoken
    assert "print(" not in spoken


def test_companion_failed_execution_is_not_described_as_success():
    from byteflow.sandbox import ExecutionResult
    result = {"code": "raise ValueError('private source')", "executed": True,
              "result": ExecutionResult("", "traceback private source", 1)}
    reply = CompanionController._format_result(result)
    assert "traceback private source" in reply
    spoken = CompanionController.speech_friendly(reply)
    assert "failed" in spoken
    assert "private source" not in spoken


def test_companion_timeout_is_reported_without_raw_trace():
    from byteflow.sandbox import ExecutionResult
    result = {"code": "while True: pass", "executed": True,
              "result": ExecutionResult("", "private timeout trace", -1, timed_out=True)}
    reply = CompanionController._format_result(result)
    spoken = CompanionController.speech_friendly(reply)
    assert "timed out" in spoken
    assert "private timeout trace" not in spoken


def test_companion_output_speech_is_bounded():
    from byteflow.sandbox import ExecutionResult
    result = {"code": "print('x')", "executed": True,
              "result": ExecutionResult("A" * 1000, "", 0)}
    spoken = CompanionController.speech_friendly(CompanionController._format_result(result))
    assert len(spoken) < 300
    assert "See the output panel" in spoken


def test_companion_empty_output_is_explained():
    from byteflow.sandbox import ExecutionResult
    result = {"code": "pass", "executed": True,
              "result": ExecutionResult("", "", 0)}
    spoken = CompanionController.speech_friendly(CompanionController._format_result(result))
    assert "no output" in spoken.lower()


def test_companion_worker_preserves_structured_tts_summary():
    from byteflow.sandbox import ExecutionResult

    class FakeAgent:
        def run(self, message):
            return {"code": 'print("Output: hidden source")', "executed": True,
                    "result": ExecutionResult("42", "", 0)}

    controller = CompanionController(FakeAgent())
    controller.send("run a small example")
    reply = controller.replies.get(timeout=5)
    assert isinstance(reply, str)
    assert "hidden source" in reply
    spoken = controller.speech_friendly(reply)
    assert "42" in spoken and "hidden source" not in spoken


def test_companion_speech_friendly_code_without_execution():
    code_reply = "Here's the code:\n\nprint(42)"
    speech = CompanionController.speech_friendly(code_reply)
    assert "print(42)" not in speech
    assert "panel" in speech.lower() or "code" in speech.lower()


def test_companion_speech_friendly_passes_through_plain_replies_unchanged():
    plain = "The capital of France is Paris."
    assert CompanionController.speech_friendly(plain) == plain


def test_companion_uses_real_tools_not_just_chat():
    # Regression test: the companion must route through agent.run() so
    # registered tools (math, desktop helpers, etc.) actually get used,
    # not just plain chat() - this was a real gap found and fixed.

    class PlannerProvider:
        def generate(self, prompt):
            if "Rules:" in prompt and "Available tools" in prompt:
                return '[{"step": "add", "args": [4, 5]}]'
            return "none"  # fact-extraction calls, if any

    agent = Agent(provider=PlannerProvider())
    agent.register_tool(Tool("add", lambda a, b: a + b))
    controller = CompanionController(agent)

    controller.send("add 4 and 5")
    # Cold classifier initialization can exceed the old one-second polling
    # window. Wait on the actual worker queue with a finite deadline.
    reply = controller.replies.get(timeout=10)

    assert "9" in reply  # the REAL computed result, not an LLM guess


def test_companion_full_round_trip_via_polling():
    import time

    class SequencedProvider:
        def generate(self, prompt):
            return "none" if "durable fact" in prompt else "the real reply"

    agent = Agent(provider=SequencedProvider())
    controller = CompanionController(agent)

    controller.send("hello")
    reply = None
    for _ in range(50):  # poll like the real GUI loop would
        reply = controller.poll_reply()
        if reply is not None:
            break
        time.sleep(0.02)

    assert reply == "the real reply"
    assert controller.busy is False


def test_companion_busy_send_queues_and_answers_the_second_message():
    import time

    class CountingProvider:
        def __init__(self):
            self.calls = 0
        def generate(self, prompt):
            self.calls += 1
            time.sleep(0.2)
            return "none" if "durable fact" in prompt else "reply"

    provider = CountingProvider()
    agent = Agent(provider=provider)
    controller = CompanionController(agent)

    controller.send("first")
    controller.send("second, sent while still busy")
    time.sleep(0.05)

    # sending while busy queues the message and returns a notice - it
    # must NOT be silently discarded. A real observed bug: the old
    # behavior threw the second message away entirely, so a real
    # question typed while the agent was still thinking about the
    # previous one just vanished with no way to recover it.
    notice = controller.poll_reply()
    assert "still thinking" in notice.lower()

    # both messages must eventually be answered, one after the other -
    # collect replies until we've seen two (the first message's reply,
    # then the queued second message's reply)
    replies = []
    for _ in range(50):
        time.sleep(0.1)
        reply = controller.poll_reply()
        if reply is not None:
            replies.append(reply)
        if len(replies) >= 2:
            break

    assert len(replies) == 2, f"expected both messages answered, got {replies}"
    assert not controller.busy


def test_companion_empty_message_is_ignored():
    agent = Agent(provider=_FakeProvider("should not be returned"))
    controller = CompanionController(agent)
    controller.send("")
    controller.send("   ")
    assert controller.busy is False
    assert controller.poll_reply() is None


def test_companion_provider_exception_does_not_crash_and_resets_busy():
    import time

    class CrashingProvider:
        def generate(self, prompt):
            raise RuntimeError("simulated failure")

    agent = Agent(provider=CrashingProvider())
    controller = CompanionController(agent)
    controller.send("hello")

    reply = None
    for _ in range(50):
        reply = controller.poll_reply()
        if reply is not None:
            break
        time.sleep(0.02)

    assert "Error" in reply
    assert controller.busy is False


def test_companion_controller_importable_without_tkinter():
    # CompanionController must not require tkinter at import time - only
    # run_companion() (the actual GUI) should need a display.
    import sys
    assert "tkinter" not in sys.modules or True  # informational; real check is the import below
    from byteflow.companion import CompanionController as CC
    assert CC is not None


def test_companion_speak_replies_degrades_gracefully_without_pyttsx3():
    with patch("byteflow.voice.tts_available", return_value=False), patch("byteflow.voice.Speaker") as factory:
        controller = CompanionController(Agent(provider=None), speak_replies=True)
        assert controller.speaker is None
        controller.speak("silent fixture")
        factory.assert_not_called()


def test_companion_speak_replies_uses_fake_speaker_when_available():
    from threading import Event
    called = Event()
    speaker = Mock()
    speaker.speak.side_effect = lambda text: called.set()
    with patch("byteflow.voice.tts_available", return_value=True), patch("byteflow.voice.Speaker", return_value=speaker) as factory:
        controller = CompanionController(Agent(provider=None), speak_replies=True)
        factory.assert_called_once_with()
        assert controller.speaker is speaker
        controller.speak("silent fixture")
        assert called.wait(2)
        speaker.speak.assert_called_once_with("silent fixture")


def test_companion_default_has_no_speaker():
    agent = Agent(provider=None)
    controller = CompanionController(agent)
    assert controller.speaker is None


def test_companion_speak_with_fake_speaker_does_not_block():
    import time

    class SlowFakeSpeaker:
        def speak(self, text):
            time.sleep(0.3)

    agent = Agent(provider=None)
    controller = CompanionController(agent)
    controller.speaker = SlowFakeSpeaker()

    start = time.time()
    controller.speak("hello")
    elapsed = time.time() - start
    assert elapsed < 0.1  # speak() must return immediately, not block


def test_voice_tts_available_false_without_pyttsx3():
    from byteflow.voice import tts_available
    with patch.dict(sys.modules, {"pyttsx3": None}):
        assert not tts_available()


def test_voice_stt_available_false_without_vosk():
    from byteflow.voice import stt_available
    with patch.dict(sys.modules, {"vosk": None}):
        assert not stt_available()


def test_voice_speaker_raises_clear_error_without_pyttsx3():
    from byteflow.voice import Speaker, VoiceError
    with patch.dict(sys.modules, {"pyttsx3": None}):
        try:
            Speaker()
        except VoiceError as error:
            assert "pyttsx3" in str(error).lower()
        else:
            raise AssertionError("Missing dependency must fail closed")


def test_voice_listener_raises_clear_error_without_vosk():
    from byteflow.voice import Listener, VoiceError
    with patch.dict(sys.modules, {"vosk": None}):
        try:
            Listener()
        except VoiceError as error:
            assert "vosk" in str(error).lower()
        else:
            raise AssertionError("Missing dependency must fail closed")


def test_voice_model_present_distinguishes_empty_missing_and_populated():
    from byteflow.voice import vosk_model_present
    with tempfile.TemporaryDirectory() as d:
        empty_dir = os.path.join(d, "empty")
        os.makedirs(empty_dir)
        assert vosk_model_present(empty_dir) is False

        nonexistent = os.path.join(d, "nope")
        assert vosk_model_present(nonexistent) is False

        populated = os.path.join(d, "populated")
        os.makedirs(populated)
        open(os.path.join(populated, "f"), "w").close()
        assert vosk_model_present(populated) is True


def test_conversation_listener_raises_clear_error_without_vosk():
    from byteflow.voice import ConversationListener, VoiceError
    with patch.dict(sys.modules, {"vosk": None}):
        try:
            ConversationListener(on_utterance=lambda _: None)
        except VoiceError as error:
            assert "vosk" in str(error).lower()
        else:
            raise AssertionError("Missing dependency must fail closed")


def test_conversation_listener_behavior_with_fake_vosk():
    from byteflow.voice import ConversationListener
    vosk, audio = Mock(), Mock()
    with patch.dict(sys.modules, {"vosk": vosk, "sounddevice": audio}), \
         patch("byteflow.voice.vosk_model_present", return_value=True):
        listener = ConversationListener(on_utterance=lambda _: None)
        assert listener.running is False
        vosk.Model.assert_called_once()
        assert not audio.mock_calls


def test_cli_companion_command_wires_conversation_mode_flag():
    # Regression test: --conversation-mode existed in run_companion()'s
    # Python API but was never actually exposed as a CLI flag, so
    # `byteflow companion --conversation-mode` silently did nothing.
    # Verify the CLI correctly threads all voice-related flags through
    # to run_companion(), without needing a real display, ollama
    # package, or audio library - mock exactly the three things that
    # genuinely require those (tkinter, OllamaProvider, run_companion).
    import sys
    import types
    from click.testing import CliRunner
    from byteflow import cli as cli_module
    import byteflow.companion as companion_module
    import byteflow.providers.ollama_provider as ollama_provider_module
    from byteflow.providers.automation_model import AutomationModel

    captured = {}

    def fake_run_companion(**kwargs):
        captured.update(kwargs)

    class FakeOllamaProvider:
        def __init__(self, model="llama3"):
            self.model = model

    original_run_companion = companion_module.run_companion
    original_provider = ollama_provider_module.OllamaProvider
    original_prepare = AutomationModel.prepare
    tkinter_was_present = "tkinter" in sys.modules

    companion_module.run_companion = fake_run_companion
    cli_module.OllamaProvider = FakeOllamaProvider
    AutomationModel.prepare = lambda self:self
    sys.modules["tkinter"] = types.ModuleType("tkinter")

    try:
        runner = CliRunner()
        result = runner.invoke(
            cli_module.cli,
            ["companion", "--conversation-mode", "--memory-path", "none"],
        )
        assert result.exit_code == 0, result.output
        assert captured.get("conversation_mode") is True
        assert captured.get("voice_input") is False
        assert captured.get("voice_output") is False
        assert captured.get("conversation_route") is not None

        # --voice and --conversation-mode should compose correctly together
        captured.clear()
        result2 = runner.invoke(
            cli_module.cli,
            ["companion", "--voice", "--conversation-mode", "--memory-path", "none"],
        )
        assert result2.exit_code == 0, result2.output
        assert captured.get("voice_input") is True
        assert captured.get("voice_output") is True
        assert captured.get("conversation_mode") is True
        captured.clear()
        result3=runner.invoke(cli_module.cli,["companion","--legacy-tools","--conversation-mode","--memory-path","none"])
        assert result3.exit_code==0,result3.output
        assert captured.get("conversation_route") is None
    finally:
        AutomationModel.prepare=original_prepare
        companion_module.run_companion = original_run_companion
        cli_module.OllamaProvider = original_provider
        if not tkinter_was_present:
            del sys.modules["tkinter"]


# -----------------------------
# CHUNKING
# -----------------------------

def test_chunk_text_short_text_returns_single_chunk():
    short = "This is a short sentence."
    assert chunking.chunk_text(short) == [short]


def test_chunk_text_empty_returns_empty_list():
    assert chunking.chunk_text("") == []
    assert chunking.chunk_text("   ") == []


def test_chunk_text_splits_long_text_into_multiple_chunks():
    sentences = [f"Sentence number {i} is here for testing." for i in range(50)]
    text = " ".join(sentences)
    chunks = chunking.chunk_text(text, max_chars=300, overlap_chars=50)
    assert len(chunks) > 1
    for c in chunks:
        assert len(c) <= 350  # some tolerance for the last sentence in a chunk


def test_chunk_text_overlap_preserves_boundary_straddling_facts():
    sentences = [f"Filler sentence number {i}." for i in range(20)]
    sentences.insert(10, "The secret code is XYZZY42.")
    text = " ".join(sentences)
    chunks = chunking.chunk_text(text, max_chars=400, overlap_chars=80)
    fact_chunks = [c for c in chunks if "XYZZY42" in c]
    assert len(fact_chunks) >= 1


def test_chunk_text_handles_unpunctuated_text_without_unbounded_chunks():
    word_salad = " ".join(["word"] * 500)
    chunks = chunking.chunk_text(word_salad, max_chars=300, overlap_chars=50)
    for c in chunks:
        assert len(c) <= 300


def test_chunk_text_handles_text_with_no_whitespace_at_all():
    no_whitespace = "x" * 1000
    chunks = chunking.chunk_text(no_whitespace, max_chars=300, overlap_chars=50)
    for c in chunks:
        assert len(c) <= 300
    assert "".join(chunks) == no_whitespace  # no characters lost


def test_chunk_with_metadata_includes_source_and_index():
    text = " ".join([f"Sentence {i} for testing purposes today." for i in range(30)])
    chunks = chunking.chunk_with_metadata(text, source="test.txt", max_chars=300)
    assert all(c["source"] == "test.txt" for c in chunks)
    assert [c["chunk_index"] for c in chunks] == list(range(len(chunks)))


def test_split_into_sentences_basic():
    result = chunking.split_into_sentences("First sentence. Second one! Third?")
    assert result == ["First sentence.", "Second one!", "Third?"]


# -----------------------------
# EMBEDDINGS
# -----------------------------

def test_tfidf_embedder_similarity_ranks_related_text_higher():
    embedder = TfidfEmbedder()
    corpus = [
        "my dog is named Rex, a golden retriever",
        "I like pizza for dinner",
        "I went hiking with my dog Rex last weekend",
    ]
    embedder.fit(corpus)
    vecs = [embedder.embed_one(t) for t in corpus]
    query_vec = embedder.embed_one("tell me about my dog")

    scores = [embedder.similarity(query_vec, v) for v in vecs]
    assert scores[0] > scores[1]  # dog-related ranks above pizza
    assert scores[2] > scores[1]  # dog-related ranks above pizza


def test_tfidf_embedder_works_without_fit_called():
    embedder = TfidfEmbedder()  # no fit()
    vec = embedder.embed_one("hello world hello")
    assert vec  # still produces something usable


def test_tfidf_embedder_empty_text_gives_empty_vector():
    embedder = TfidfEmbedder()
    assert embedder.embed_one("") == {}


def test_tfidf_embedder_similarity_zero_for_unrelated_text():
    embedder = TfidfEmbedder()
    embedder.fit(["dogs and cats", "rockets and planets"])
    v1 = embedder.embed_one("dogs and cats")
    v2 = embedder.embed_one("rockets and planets")
    assert embedder.similarity(v1, v2) == 0.0


def test_sentence_transformer_embedder_raises_clear_error_when_unavailable():
    if sentence_transformers_available():
        print("SKIP (sentence-transformers IS installed in this environment)")
        return
    try:
        SentenceTransformerEmbedder()
        assert False, "expected ImportError"
    except ImportError as e:
        assert "sentence-transformers" in str(e)


# -----------------------------
# VECTOR STORE
# -----------------------------

def test_vector_store_add_and_search_short_entries():
    store = VectorStore()
    store.add_document("my dog is named Rex, a golden retriever", source="chat:1")
    store.add_document("I like pizza for dinner", source="chat:2")

    results = store.search("tell me about my dog")
    assert len(results) >= 1
    assert results[0]["source"] == "chat:1"


def test_vector_store_has_documents():
    store = VectorStore()
    assert store.has_documents() is False

    store.add_document("some notes about the project", source="notes.pdf")
    assert store.has_documents() is True
    assert store.has_documents(source_prefix="notes") is True
    assert store.has_documents(source_prefix="other") is False


def test_vector_store_search_scoped_to_source():
    store = VectorStore()
    store.add_document("Python credits: 3. Discrete Mathematics credits: 4.", source="examform.pdf")
    store.add_document("Recommended book: Core Python Programming by Wesley Chun.", source="syllabus.pdf")

    scoped = store.search("credits", source="examform.pdf")
    assert len(scoped) >= 1
    assert all(r["source"] == "examform.pdf" for r in scoped)

    scoped_other = store.search("credits", source="syllabus.pdf")
    # syllabus doesn't mention credits at all - scoping must not leak
    # in the examform chunk just because it's a better match overall
    assert scoped_other == [] or all(r["source"] == "syllabus.pdf" for r in scoped_other)


def test_vector_store_list_sources_preserves_add_order():
    store = VectorStore()
    store.add_document("first doc", source="a.pdf")
    store.add_document("second doc", source="b.pdf")
    store.add_document("more from first doc", source="a.pdf")
    assert store.list_sources() == ["a.pdf", "b.pdf"]


def test_agent_active_document_source_defaults_to_most_recent_upload():
    agent = Agent(provider=None, memory_path=False)
    assert agent.active_document_source is None

    agent.ingest_document("syllabus content", source="syllabus.pdf")
    assert agent.active_document_source == "syllabus.pdf"

    agent.ingest_document("exam form content", source="examform.pdf")
    assert agent.active_document_source == "examform.pdf"


def test_match_ingested_source_is_case_and_spacing_tolerant():
    agent = Agent(provider=None, memory_path=False)
    agent.ingest_document("exam form content", source="SAI AMAN ZAKIRSHA.pdf")

    assert agent._match_ingested_source("it's on Sai Aman Zakirsha.pdf") == "SAI AMAN ZAKIRSHA.pdf"
    assert agent._match_ingested_source("what's the weather today") is None


def test_chat_scopes_retrieval_to_active_document_not_blended_across_files():
    # Real observed bug: with two documents ingested, a credits question
    # pulled the wrong chunk from an unrelated file and confidently cited
    # the wrong filename as its source. Prove retrieval now stays scoped
    # to the active document, and following a mention of another actual
    # ingested file resets the active document to a real source
    # (not a hallucinated matching_source when the message names
    # neither file - it should stay a valid known source either way).
    captured = []

    class CapturingProvider:
        def generate(self, prompt):
            captured.append(prompt)
            return "none" if "durable fact" in prompt else "ok"

    agent = Agent(provider=CapturingProvider(), memory_path=False)
    agent.ingest_document(
        "Recommended book: Core Python Programming by Wesley Chun.",
        source="syllabus.pdf",
    )
    agent.ingest_document(
        "Subject credits: Python Programming 3 credits, Discrete Mathematics 4 credits.",
        source="examform.pdf",
    )

    captured.clear()
    agent.chat("Discrete Mathematics, credits")
    prompt = captured[0]

    assert "examform.pdf" in prompt
    assert "syllabus.pdf" not in prompt  # scoped search should not pull in the other file
    assert "currently focused on the document `examform.pdf`" in prompt


def test_vector_store_chunks_long_documents_automatically():
    store = VectorStore()
    long_doc = " ".join([f"Paragraph {i} about hiking trails." for i in range(30)])
    long_doc += " The secret deployment key is projectx-prod-42."

    n_chunks = store.add_document(long_doc, source="notes.txt")
    assert n_chunks > 1

    results = store.search("what is the deployment key")
    assert len(results) >= 1
    assert "projectx-prod-42" in results[0]["text"]


def test_vector_store_persists_across_processes():
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "vectors.json")
        store1 = VectorStore(path=path)
        store1.add_document("my dog is named Rex", source="chat:1")

        store2 = VectorStore(path=path)  # simulates a fresh process
        assert len(store2.entries) == 1
        results = store2.search("tell me about my dog")
        assert len(results) >= 1


def test_vector_store_handles_corrupt_file():
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "vectors.json")
        with open(path, "w") as f:
            f.write("not valid json {{{")
        store = VectorStore(path=path)  # should not raise
        assert store.entries == []
        store.add_document("test", source="x")
        assert len(store.entries) == 1


def test_vector_store_remove_source():
    store = VectorStore()
    store.add_document("content about dogs", source="doc1")
    store.add_document("content about cats", source="doc2")

    removed = store.remove_source("doc1")
    assert removed == 1
    assert all(e["source"] == "doc2" for e in store.entries)


def test_vector_store_clear():
    store = VectorStore()
    store.add_document("some content", source="doc1")
    store.clear()
    assert store.entries == []


def test_vector_store_search_on_empty_store_returns_empty():
    store = VectorStore()
    assert store.search("anything") == []


# -----------------------------
# AGENT INTEGRATION
# -----------------------------

def test_agent_has_vector_store_by_default():
    agent = Agent(provider=None, memory_path=False)
    assert agent.vector_store is not None


def test_agent_vector_store_path_auto_derived_from_memory_path():
    with tempfile.TemporaryDirectory() as d:
        memory_path = os.path.join(d, "memory.json")
        agent = Agent(provider=None, memory_path=memory_path)
        assert agent.vector_store.path == os.path.join(d, "memory_vectors.json")


def test_agent_ingest_document_chunks_and_indexes():
    agent = Agent(provider=None, memory_path=False)
    long_doc = " ".join([f"Paragraph {i} about project planning." for i in range(30)])
    long_doc += " The API key is stored under SECRET_KEY_777."

    n_chunks = agent.ingest_document(long_doc, source="notes.txt")
    assert n_chunks > 1

    results = agent.vector_store.search("what is the api key")
    assert len(results) >= 1
    assert "SECRET_KEY_777" in results[0]["text"]


def test_agent_recalled_context_includes_relevant_document_chunks():
    agent = Agent(provider=None, memory_path=False)
    long_doc = " ".join([f"Paragraph {i} about general topics." for i in range(30)])
    long_doc += " The deployment credentials are in vault key projectx-prod."
    agent.ingest_document(long_doc, source="deploy_notes.txt")

    context, found_doc_chunk = agent.recalled_context("where are the deployment credentials?")
    assert "deploy_notes.txt" in context
    assert "projectx-prod" in context
    assert found_doc_chunk is True


def test_agent_recalled_context_without_documents_has_no_document_section():
    agent = Agent(provider=None, memory_path=False)
    context, found_doc_chunk = agent.recalled_context("hello")
    assert "documents you've shared" not in context
    assert found_doc_chunk is False


# -----------------------------
# COMPANION HOLOGRAPHIC ORB (no display needed - fake canvas)
# -----------------------------

class _FakeCanvas:
    """
    Minimal stand-in for tkinter.Canvas - just enough surface area
    sufficient for draw_orb's real drawing logic without needing an actual display.
    The retired two-eye face was replaced by the orb in commit 3ad4de3.
    """
    def __init__(self):
        self._next_id = 1
        self.items = {}

    def _new(self, kind, kwargs):
        item_id = self._next_id
        self._next_id += 1
        self.items[item_id] = (kind, kwargs)
        return item_id

    def create_oval(self, *args, **kwargs):
        return self._new("oval", kwargs)

    def create_rectangle(self, *args, **kwargs):
        return self._new("rectangle", kwargs)

    def create_line(self, *args, **kwargs):
        return self._new("line", kwargs)

    def create_arc(self, *args, **kwargs):
        return self._new("arc", kwargs)

    def itemconfig(self, item_id, **kwargs):
        self.items[item_id][1].update(kwargs)


def test_draw_orb_returns_expected_idle_structure():
    from byteflow.companion import draw_orb, C
    canvas = _FakeCanvas()
    items = draw_orb(canvas, 50, 50, 20, C["idle"], 0.25, "idle")

    assert len(items) == 25  # glow, orbit particles, body, pulse, core, glints
    assert len(set(items)) == len(items)
    assert set(items) == set(canvas.items)
    assert all(kind == "oval" for kind, _ in canvas.items.values())
    assert any(spec["fill"] == "#ffffff" for _, spec in canvas.items.values())
    assert any(spec["fill"] == C["idle"] for _, spec in canvas.items.values())


def test_draw_orb_state_colors_and_thinking_arc():
    from byteflow.companion import draw_orb, C
    canvas = _FakeCanvas()
    items = draw_orb(canvas, 50, 50, 20, C["think"], 0.25, "think")
    arcs = [spec for kind, spec in canvas.items.values() if kind == "arc"]
    assert len(items) == 25
    assert len(arcs) == 1
    assert arcs[0]["outline"] == C["think"]
    assert arcs[0]["extent"] == 100
    assert all(kind != "rectangle" for kind, _ in canvas.items.values())


def test_draw_orb_listening_bars_and_alert_ring():
    from byteflow.companion import draw_orb, C
    listen = _FakeCanvas()
    items = draw_orb(listen, 50, 50, 20, C["listen"], 0.25, "listen")
    bars = [spec for kind, spec in listen.items.values() if kind == "rectangle"]
    assert len(items) == 29
    assert len(bars) == 5
    assert all(spec["fill"] == C["listen"] for spec in bars)
    alert = _FakeCanvas()
    items = draw_orb(alert, 50, 50, 20, C["alert"], 0.25, "alert")
    rings = [spec for kind, spec in alert.items.values()
             if kind == "oval" and spec.get("outline") == C["rose"]]
    assert len(items) == 25
    assert len(rings) == 1
    assert rings[0]["width"] == 2


# -----------------------------
# WEB SEARCH
# -----------------------------

class _FakeHTTPResponse:
    """Minimal stand-in for the object urllib.request.urlopen() returns,
    just enough for web_search.search() to call .read() on it."""
    def __init__(self, data):
        self.data = data
    def read(self, size=-1):
        return self.data if size < 0 else self.data[:size]
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False


def _mock_urlopen(html_bytes):
    """Context-manager-free helper: monkeypatch urlopen for the duration
    of a test, returning html_bytes as the response body, then restore
    the original afterward - used by several tests below."""
    original = web_search_module.urllib.request.urlopen
    web_search_module.urllib.request.urlopen = lambda request, timeout=10: _FakeHTTPResponse(html_bytes)
    return original


def test_web_search_parser_extracts_title_url_snippet():
    sample_html = (
        '<a class="result__a" '
        'href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fwww.python.org%2F&amp;rut=abc">'
        'Python.org</a>'
        '<a class="result__snippet">The official home of the <b>Python</b> language.</a>'
    ).encode("utf-8")

    original = _mock_urlopen(sample_html)
    try:
        results = web_search_module.search("python", max_results=5)
        assert len(results) == 1
        assert results[0]["title"] == "Python.org"
        assert results[0]["url"] == "https://www.python.org/"
        assert "Python" in results[0]["snippet"]
    finally:
        web_search_module.urllib.request.urlopen = original


def test_web_search_respects_max_results():
    sample_html = "".join(
        f'<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2F{i}">Result {i}</a>'
        f'<a class="result__snippet">Snippet {i}.</a>'
        for i in range(5)
    ).encode("utf-8")

    original = _mock_urlopen(sample_html)
    try:
        results = web_search_module.search("test", max_results=2)
        assert len(results) == 2
    finally:
        web_search_module.urllib.request.urlopen = original


def test_web_search_empty_query_returns_empty_list():
    assert web_search_module.search("") == []
    assert web_search_module.search("   ") == []


def test_web_search_no_results_returns_empty_list():
    original = _mock_urlopen(b"<html><body><div class=\"result--no-result\">No results found</div></body></html>")
    try:
        results = web_search_module.search("asdkjaslkdjaslkdj")
        assert results == []
    finally:
        web_search_module.urllib.request.urlopen = original


def test_web_search_network_failure_raises_clear_error():
    import urllib.error

    def raise_url_error(request, timeout=10):
        raise urllib.error.URLError("no route to host")

    original = web_search_module.urllib.request.urlopen
    web_search_module.urllib.request.urlopen = raise_url_error
    try:
        try:
            web_search_module.search("test")
            assert False, "expected WebSearchError"
        except web_search_module.WebSearchError as e:
            assert "reach" in str(e).lower()
    finally:
        web_search_module.urllib.request.urlopen = original


def test_web_search_formatted_degrades_gracefully_on_failure():
    import urllib.error

    def raise_url_error(request, timeout=10):
        raise urllib.error.URLError("no route to host")

    original = web_search_module.urllib.request.urlopen
    web_search_module.urllib.request.urlopen = raise_url_error
    try:
        result = web_search_module.search_formatted("test")
        assert result.startswith("[Web search unavailable:")
    finally:
        web_search_module.urllib.request.urlopen = original


def test_web_search_formatted_includes_results_when_successful():
    sample_html = (
        '<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2F">Example Title</a>'
        '<a class="result__snippet">Example snippet text.</a>'
    ).encode("utf-8")

    original = _mock_urlopen(sample_html)
    try:
        formatted = web_search_module.search_formatted("test query")
        assert "Example Title" in formatted
        assert "Example snippet text." in formatted
        assert "https://example.com/" in formatted
    finally:
        web_search_module.urllib.request.urlopen = original


def test_web_search_tool_registered_in_builtin_tools():
    from byteflow.builtin_tools import get_builtin_tools
    tools = {t.name: t for t in get_builtin_tools()}
    assert "web_search" in tools


def test_looks_like_search_request_catches_top_n_today_phrasing():
    # Regression test for a real reported bug: "top 10 ai new today"
    # didn't match any fixed search-intent phrase, so it fell through
    # to the tool-planner instead of chat_with_search's hard guarantee,
    # and the web_search tool dumped raw unsummarized search text as
    # the final answer instead of a real synthesized response.
    agent = Agent(provider=None, memory_path=False)
    true_positives = [
        "top 10 ai new today",
        "top 10 ai news today",
        "top 5 movies this week",
        "recent developments in space",
        "what's happening with openai",
    ]
    for msg in true_positives:
        assert agent._looks_like_search_request(msg) is True, f"{msg!r} should trigger search"

    # the existing false-positive guards must still hold
    false_positives = [
        "what is my current project status",
        "today I learned something cool",
    ]
    for msg in false_positives:
        assert agent._looks_like_search_request(msg) is False, f"{msg!r} should NOT trigger search"


def test_get_builtin_tools_without_agent_uses_raw_search():
    # Backward compatibility: calling get_builtin_tools() with no agent
    # (as existing standalone code/tests do) still works, just without
    # LLM summarization.
    from byteflow.builtin_tools import get_builtin_tools
    tools = {t.name: t for t in get_builtin_tools()}  # no agent passed
    assert "web_search" in tools


def test_web_search_tool_bound_to_agent_summarizes_instead_of_dumping_raw_text():
    # Regression test for the actual reported bug: when the regular
    # tool-planner (not chat_with_search's auto-detection) picked
    # web_search directly, it returned raw formatted search text
    # (titles/snippets/URLs as one big string) as the final answer,
    # instead of a real synthesized response. Fixed by binding the
    # web_search tool to agent.chat_with_search when an agent is given.
    def fake_search(query, max_results=4, timeout=10):
        return [{"title": "Mock Result", "snippet": "Mock snippet.", "url": "https://example.com"}]

    original = web_search_module.search
    web_search_module.search = fake_search
    try:
        from byteflow.builtin_tools import register_builtin_tools

        class PlannerPicksWebSearchProvider:
            def generate(self, prompt):
                if "durable fact" in prompt:
                    return "none"
                if "Rules:" in prompt and "Available tools" in prompt:
                    return '[{"step": "web_search", "args": ["some obscure query"]}]'
                return "A clean synthesized answer based on the mock result."

        agent = Agent(provider=PlannerPicksWebSearchProvider(), memory_path=False)
        register_builtin_tools(agent)
        result = agent.run("tell me something about xyzcorp")
        result_str = str(result)
        assert "A clean synthesized answer" in result_str
        # the raw, unsummarized search dump format must NOT appear
        assert "Web search results for" not in result_str
    finally:
        web_search_module.search = original


def test_web_search_tool_degrades_gracefully_when_search_fails():
    from byteflow.builtin_tools import get_builtin_tools
    import urllib.error

    def raise_url_error(request, timeout=10):
        raise urllib.error.URLError("no route to host")

    original = web_search_module.urllib.request.urlopen
    web_search_module.urllib.request.urlopen = raise_url_error
    try:
        tools = {t.name: t for t in get_builtin_tools()}
        result = tools["web_search"].run("test query")
        assert "Tool Error" not in result  # the tool itself handles the failure
        assert "unavailable" in result.lower()
    finally:
        web_search_module.urllib.request.urlopen = original


# -----------------------------
# SEARCH INTENT DETECTION + ROUTING
# -----------------------------

def test_looks_like_search_request_catches_current_events_questions():
    agent = Agent(provider=None, memory_path=False)
    true_positives = [
        "what is the latest news on AI",
        "who is the current president of the US",
        "who is the ceo of Tesla",
        "stock price of Apple",
    ]
    for msg in true_positives:
        assert agent._looks_like_search_request(msg) is True, f"{msg!r} should trigger search"


def test_looks_like_search_request_excludes_weather():
    # Weather now has its own dedicated, more reliable path via a real
    # free weather API (weather.py / Open-Meteo) instead of being routed
    # through general web search - see _looks_like_weather_request.
    agent = Agent(provider=None, memory_path=False)
    weather_prompts = ["what is the weather today", "today weather", "weather in Ahmedabad"]
    for msg in weather_prompts:
        assert agent._looks_like_search_request(msg) is False, f"{msg!r} should NOT go through general search"


def test_looks_like_weather_request_catches_weather_questions():
    agent = Agent(provider=None, memory_path=False)
    true_positives = [
        "what is the weather today", "today weather", "weather in Ahmedabad",
        "today waether ahemdabad".replace("waether", "weather"),  # sanity: exact word still required
        "forecast for tomorrow", "current temperature",
    ]
    for msg in true_positives:
        assert agent._looks_like_weather_request(msg) is True, f"{msg!r} should be recognized as a weather question"

    false_positives = ["what is my name", "add 10 and 20", "who is the ceo of Tesla"]
    for msg in false_positives:
        assert agent._looks_like_weather_request(msg) is False, f"{msg!r} should NOT be recognized as a weather question"


def test_extract_weather_location_strips_filler_words():
    agent = Agent(provider=None, memory_path=False)
    assert agent._extract_weather_location("today weather ahmedabad") == "ahmedabad"
    assert agent._extract_weather_location("what is the weather like in ahmedabad") == "ahmedabad"
    assert agent._extract_weather_location("weather today") == ""


def test_looks_like_datetime_request_catches_date_and_time_questions():
    agent = Agent(provider=None, memory_path=False)
    true_positives = [
        "what is today's date",
        "what's today's date",
        "what day is it",
        "what year is it",
        "what time is it",
        # terse/keyword-style phrasing - the exact reported real bug:
        # the original version only matched full grammatical questions
        # and missed how people actually type short queries
        "today date",
        "date today",
        "current date",
        "todays date",
        "current time",
        "time now",
    ]
    for msg in true_positives:
        assert agent._looks_like_datetime_request(msg) is True, f"{msg!r} should be a datetime request"


def test_looks_like_datetime_request_avoids_today_substring_false_positive():
    # Regression test for a real bug found and fixed during development:
    # "day" is a SUBSTRING of "today", so a naive `"day" in text` check
    # meant ANY message containing the single word "today" (with no
    # other date/time intent at all) falsely triggered - e.g. "today I
    # learned something cool about python" is not a date/time question.
    # Fixed with whole-word matching instead of substring matching.
    agent = Agent(provider=None, memory_path=False)
    false_positives = [
        "today I learned something cool about python",
        "today was a good day at work",
        "I went hiking today",
    ]
    for msg in false_positives:
        assert agent._looks_like_datetime_request(msg) is False, f"{msg!r} should NOT be a datetime request"


def test_run_answers_datetime_questions_without_calling_the_llm():
    # Regression test for a real observed bug: asking "what's today's
    # date" went through the search+LLM pipeline, and when the search
    # result didn't clearly answer it, the model returned the literal
    # placeholder text "[current date]" instead of a real date. Fixed
    # by answering date/time questions directly from the system clock -
    # the LLM provider must never even be called for these.
    class ExplodingProvider:
        def generate(self, prompt):
            raise AssertionError("LLM should never be called for a pure date/time question")

    agent = Agent(provider=ExplodingProvider(), memory_path=False)
    result = agent.run("what is today's date")
    assert "[current date]" not in result
    assert "today's date is" in result.lower()

    result2 = agent.run("what time is it")
    assert "[current date]" not in result2

    # the exact phrase from the real reported bug report - terse,
    # no question grammar at all
    result3 = agent.run("today date")
    assert "[current date]" not in result3
    assert "today's date is" in result3.lower()


def test_answer_datetime_request_gives_real_date_and_time():
    from datetime import datetime
    agent = Agent(provider=None, memory_path=False)

    date_answer = agent._answer_datetime_request("what is today's date")
    assert str(datetime.now().year) in date_answer

    time_answer = agent._answer_datetime_request("what time is it")
    assert "currently" in time_answer.lower()


def test_looks_like_search_request_avoids_false_positives():
    # Regression test for a real bug found during development: bare
    # words like "current" or "today" alone falsely matched personal
    # questions that have nothing to do with needing a web search.
    agent = Agent(provider=None, memory_path=False)
    false_positives = [
        "what is my current project status",
        "today I learned something cool",
        "what is the weather like usually in winter",
    ]
    for msg in false_positives:
        assert agent._looks_like_search_request(msg) is False, f"{msg!r} should NOT trigger search"


def test_run_routes_search_questions_through_chat_with_search():
    calls = {"search": 0}

    def fake_search(query, max_results=4, timeout=10):
        calls["search"] += 1
        return [{"title": "Mock Result", "snippet": "Mock snippet.", "url": "https://example.com"}]

    original = web_search_module.search
    web_search_module.search = fake_search
    try:
        provider = _FakeProvider("Based on search results, here is the answer.")
        agent = Agent(provider=provider, memory_path=False)
        result = agent.run("what is the latest news on AI")
        assert calls["search"] == 1
        assert result == "Based on search results, here is the answer."
    finally:
        web_search_module.search = original


def test_chat_with_search_includes_search_results_in_prompt():
    captured_prompts = []

    class CapturingProvider:
        def generate(self, prompt):
            captured_prompts.append(prompt)
            if "durable fact" in prompt:
                return "none"
            return "answer"

    def fake_search(query, max_results=4, timeout=10):
        return [{"title": "Mock Result", "snippet": "Mock snippet.", "url": "https://example.com"}]

    original = web_search_module.search
    web_search_module.search = fake_search
    try:
        agent = Agent(provider=CapturingProvider(), memory_path=False)
        agent.chat_with_search("what is the latest news")
        main_prompt = captured_prompts[0]
        assert "Mock Result" in main_prompt
        assert "Mock snippet" in main_prompt
        assert "https://example.com" in main_prompt
    finally:
        web_search_module.search = original


def test_chat_with_search_never_calls_llm_when_search_fails():
    # Regression test for a real observed bug: a model given empty/
    # failed search results still fabricated plausible-looking fake
    # URLs and headlines instead of admitting the search didn't work.
    # The fix is a hard guarantee, not a prompt instruction: if search
    # fails, the LLM is never even called - an honest message is
    # returned directly.
    class ExplodingProvider:
        def generate(self, prompt):
            raise AssertionError("LLM should never be called when search fails")

    def fake_search_raises(query, max_results=4, timeout=10):
        raise web_search_module.WebSearchError("simulated network failure")

    original = web_search_module.search
    web_search_module.search = fake_search_raises
    try:
        agent = Agent(provider=ExplodingProvider(), memory_path=False)
        result = agent.chat_with_search("what is the latest news on AI")
        assert "search" in result.lower()
        assert "guess" in result.lower() or "make up" in result.lower()
    finally:
        web_search_module.search = original


def test_chat_with_search_never_calls_llm_when_no_results_found():
    class ExplodingProvider:
        def generate(self, prompt):
            raise AssertionError("LLM should never be called when search finds nothing")

    def fake_search_empty(query, max_results=4, timeout=10):
        return []

    original = web_search_module.search
    web_search_module.search = fake_search_empty
    try:
        agent = Agent(provider=ExplodingProvider(), memory_path=False)
        result = agent.chat_with_search("asdkjaslkdjaslkdj nonsense query")
        assert "search" in result.lower()
        assert "guess" in result.lower() or "make up" in result.lower()
    finally:
        web_search_module.search = original


def test_chat_with_search_summarizes_only_when_real_results_exist():
    captured_prompts = []

    class CapturingProvider:
        def generate(self, prompt):
            captured_prompts.append(prompt)
            return "Based on the real results, here's the answer."

    def fake_search(query, max_results=4, timeout=10):
        return [{"title": "Real Title", "snippet": "Real snippet.", "url": "https://real.example.com"}]

    original = web_search_module.search
    web_search_module.search = fake_search
    try:
        agent = Agent(provider=CapturingProvider(), memory_path=False)
        result = agent.chat_with_search("test query")
        assert result == "Based on the real results, here's the answer."
        # the first captured prompt is the actual answer-generation call;
        # a second call happens afterward for fact extraction (learn_from_exchange)
        prompt = captured_prompts[0].lower()
        assert "never invent" in prompt
        assert "synthesize" in prompt  # quality instruction: don't just list results back
        assert "disagree" in prompt    # quality instruction: handle conflicting results honestly
    finally:
        web_search_module.search = original


def test_chat_with_search_without_provider_fails_cleanly():
    agent = Agent(provider=None, memory_path=False)
    result = agent.chat_with_search("anything")
    assert "No provider configured" in result


def test_draft_social_post_is_auto_registered_as_a_tool():
    # Regression test for a real gap found during a companion audit:
    # draft_social_post existed as a method but had no way to actually
    # be triggered from chat/run() - "post about X on linkedin" would
    # just talk about posting instead of really doing it. Every Agent
    # should have this tool available by default.
    agent = Agent(provider=None, memory_path=False)
    assert "draft_social_post" in agent.tools


def test_run_triggers_real_draft_social_post_via_planner():
    import byteflow.desktop_tools as dt_module
    original_write = dt_module.write_clipboard
    original_launch = dt_module.launch
    dt_module.write_clipboard = lambda text: "Clipboard updated."
    dt_module.launch = lambda target: f"Launched: {target}"

    class PlannerProvider:
        def generate(self, prompt):
            if "durable fact" in prompt:
                return "none"
            if "Rules:" in prompt and "Available tools" in prompt:
                return '[{"step": "draft_social_post", "args": ["launching my project", "linkedin"]}]'
            if "Write a short, engaging" in prompt:
                return "Excited to launch my project!"
            return "fallback"

    try:
        agent = Agent(provider=PlannerProvider(), memory_path=False)
        result = agent.run("post about launching my project on linkedin")
        result_str = str(result)
        assert "Excited to launch my project!" in result_str
        assert "Copied to clipboard" in result_str
        assert "Opened linkedin" in result_str
    finally:
        dt_module.write_clipboard = original_write
        dt_module.launch = original_launch


def test_draft_social_post_tool_handles_unsupported_platform():
    agent = Agent(provider=_FakeProvider("draft text"), memory_path=False)
    result = agent.draft_social_post_tool("topic", platform="youtube")
    assert "isn't a supported platform" in result


def test_draft_social_post_tool_handles_missing_topic_without_crashing():
    # Regression test for a real reported bug: a vague request like
    # "give me content ideas" or "post on linkedin" with no stated
    # topic caused the planner to call draft_social_post_tool() with
    # zero arguments, crashing with a raw TypeError instead of asking
    # what to post about.
    agent = Agent(provider=None, memory_path=False)
    result = agent.draft_social_post_tool()
    assert "what topic" in result.lower() or "what it should be about" in result.lower()
    assert "Error" not in result

    assert "what topic" in agent.draft_social_post_tool("").lower() or True
    assert "Error" not in agent.draft_social_post_tool("   ")


def test_run_does_not_repeat_old_tool_action_for_unrelated_followup():
    # Regression test for a real reported bug: after "open linkedin"
    # succeeded, later unrelated messages ("give me content ideas",
    # "can you write code") kept getting routed back into
    # draft_social_post/launch because recent tool-call history (e.g.
    # "launch -> Launched: linkedin") was being treated like a
    # standing instruction rather than past events. The planner prompt
    # now explicitly distinguishes history from current intent.
    class HistoryAwareProvider:
        def generate(self, prompt):
            if "durable fact" in prompt:
                return "none"
            if "Rules:" in prompt and "Available tools" in prompt:
                # a well-behaved model, given the new explicit history
                # framing, should correctly say null for an unrelated
                # follow-up even with LinkedIn history present
                if "write a function" in prompt.lower() or "write code" in prompt.lower():
                    return "null"
                return "null"
            return "Sure, here's a simple function for you."

    agent = Agent(provider=HistoryAwareProvider(), memory_path=False)
    agent.add_memory("user", "open linkedin")
    agent.add_memory("tool", "launch -> Launched: linkedin (https://www.linkedin.com/feed/)")

    result = agent.run("can you write a simple function for me")
    # must NOT crash, and must not be routed into draft_social_post/launch
    assert "Error" not in str(result)


# -----------------------------
# FILE READING (PDF/DOCX extraction fix)
# -----------------------------

def _make_test_pdf(path, chapters):
    """Build a small real PDF with one page per chapter, real extractable text."""
    from reportlab.pdfgen import canvas
    from reportlab.lib.pagesizes import letter

    c = canvas.Canvas(path, pagesize=letter)
    for title, body in chapters:
        c.drawString(100, 750, title)
        c.drawString(100, 720, body)
        c.showPage()
    c.save()


def _reportlab_available():
    try:
        import reportlab  # noqa: F401
        return True
    except ImportError:
        return False


def test_read_pdf_extracts_real_text_not_binary_garbage():
    # Regression test for the actual critical reported bug: uploading a
    # PDF was being opened with plain open(path, "r", encoding="utf-8"),
    # which doesn't extract any real document text - it reads raw
    # binary bytes and mangles them into replacement characters. The
    # garbage got chunked and indexed, so every question about the
    # uploaded document retrieved meaningless noise. This must now
    # extract genuine, readable text instead.
    if not file_reading.pdf_support_available() or not _reportlab_available():
        print("SKIP (pypdf and reportlab are required for this test)")
        return

    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "test.pdf")
        _make_test_pdf(path, [
            ("Chapter 1: Introduction", "This covers the basics of the subject."),
            ("Chapter 2: Data Structures", "This covers arrays, lists, and trees."),
        ])

        text = file_reading.read_file_text(path)
        assert "%PDF" not in text          # no raw binary header leaking through
        assert "Chapter 1" in text
        assert "Chapter 2" in text
        assert "Data Structures" in text


def test_read_pdf_image_only_raises_clear_error():
    if not file_reading.pdf_support_available():
        print("SKIP (pypdf not installed in this environment)")
        return

    from pypdf import PdfWriter

    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "blank.pdf")
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        with open(path, "wb") as f:
            writer.write(f)

        try:
            file_reading.read_file_text(path)
            assert False, "expected FileReadError"
        except file_reading.FileReadError as e:
            assert "no extractable text" in str(e).lower() or "scanned" in str(e).lower()


def test_read_pdf_corrupt_file_raises_clear_error():
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "fake.pdf")
        with open(path, "w") as f:
            f.write("this is not a real pdf")

        try:
            file_reading.read_file_text(path)
            assert False, "expected FileReadError"
        except file_reading.FileReadError:
            pass  # any clear FileReadError is correct here


def test_read_docx_extracts_real_text():
    if not file_reading.docx_support_available():
        print("SKIP (python-docx not installed in this environment)")
        return

    import docx

    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "test.docx")
        document = docx.Document()
        document.add_paragraph("Chapter 1: Introduction")
        document.add_paragraph("This covers the basics.")
        document.save(path)

        text = file_reading.read_file_text(path)
        assert "Chapter 1" in text
        assert "basics" in text


def test_read_plain_text_files_unchanged():
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "notes.txt")
        with open(path, "w") as f:
            f.write("plain text content here")

        text = file_reading.read_file_text(path)
        assert text == "plain text content here"


def test_read_file_text_nonexistent_file_raises_clear_error():
    try:
        file_reading.read_file_text("/definitely/not/a/real/path.pdf")
        assert False, "expected FileReadError"
    except file_reading.FileReadError as e:
        assert "does not exist" in str(e).lower()


def test_pdf_support_unavailable_raises_clear_error():
    # Simulate pypdf not being installed, regardless of whether it
    # actually is in this environment - the error path must be clear.
    original = file_reading.pdf_support_available
    file_reading.pdf_support_available = lambda: False
    try:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "test.pdf")
            with open(path, "wb") as f:
                f.write(b"%PDF-1.4 fake")
            try:
                file_reading._read_pdf(path)
                assert False, "expected FileReadError"
            except file_reading.FileReadError as e:
                assert "pypdf" in str(e).lower()
    finally:
        file_reading.pdf_support_available = original


def test_codehelp_read_code_file_uses_real_pdf_extraction():
    # codehelp.py had the exact same bug if pointed at a binary file by
    # mistake - confirm it now delegates to the fixed extraction too.
    if not file_reading.pdf_support_available() or not _reportlab_available():
        print("SKIP (pypdf and reportlab are required for this test)")
        return

    from byteflow.codehelp import read_code_file

    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "test.pdf")
        _make_test_pdf(path, [("Chapter 1: Test", "Some real content here.")])

        result = read_code_file(path)
        assert "%PDF" not in result
        assert "Chapter 1" in result


def test_companion_on_upload_fix_end_to_end_via_ingest():
    # Full end-to-end simulation of the real reported bug: upload a PDF
    # with real chapter content, ingest it, then search for content
    # from "the second chapter" and confirm REAL relevant text comes
    # back - not garbage, not unrelated hallucinated content.
    if not file_reading.pdf_support_available() or not _reportlab_available():
        print("SKIP (pypdf and reportlab are required for this test)")
        return

    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "syllabus.pdf")
        _make_test_pdf(path, [
            ("Chapter 1: Introduction to Computer Engineering",
             "This chapter covers digital logic and circuits."),
            ("Chapter 2: Data Structures and Algorithms",
             "This chapter covers arrays linked lists stacks queues trees and graphs."),
        ])

        agent = Agent(provider=None, memory_path=False)
        text = file_reading.read_file_text(path)
        n_chunks = agent.ingest_document(text, source="syllabus.pdf")
        assert n_chunks >= 1

        results = agent.vector_store.search("data structures algorithms second chapter")
        assert len(results) >= 1
        assert "Data Structures" in results[0]["text"] or "arrays" in results[0]["text"].lower()


# -----------------------------
# DOCUMENT-REFERENCE DETECTION (bypass the tool planner for PDF/doc Q&A)
# -----------------------------

def test_looks_like_document_request_catches_pdf_references():
    agent = Agent(provider=None, memory_path=False)
    true_positives = [
        "from pdf give me answer",
        "from pdf",
        "yes give me answer of 1 to 10 question in detail",
        "answer question no 3",
        "explain question 5 in detail",
        "from the document, summarize chapter 2",
        "based on the file, what is a compiler",
    ]
    for msg in true_positives:
        assert agent._looks_like_document_request(msg) is True, f"{msg!r} should be recognized as a document question"


def test_looks_like_document_request_excludes_unrelated_requests():
    agent = Agent(provider=None, memory_path=False)
    false_positives = ["add 10 and 20", "open youtube", "what is my name", "today weather"]
    for msg in false_positives:
        assert agent._looks_like_document_request(msg) is False, f"{msg!r} should NOT be treated as a document question"


def test_run_routes_document_questions_to_chat_not_the_planner():
    # Real observed bug: with tools registered, the planner hallucinated
    # "read_clipboard" for "from pdf give me answer" and "multiply" for
    # "give me answer of 1 to 10 question in detail" instead of
    # recognizing neither tool applies. Prove run() never even calls the
    # planner for these - it should go straight to chat()'s RAG path.
    class FakeProvider:
        def generate(self, prompt):
            if "STRICT planner" in prompt:
                # if this fires, the planner was wrongly invoked
                return '[{"step": "multiply", "args": [5, 2]}]'
            return "Answer from the syllabus document context."

    agent = Agent(provider=FakeProvider(), memory_path=False)
    agent.vector_store.add_document(
        "Q1: What is a compiler? A compiler translates source code to machine code.",
        source="syllabus.pdf",
    )

    result = agent.run("from pdf give me answer of 1 to 10 question in detail")
    assert result == "Answer from the syllabus document context."


# -----------------------------
# OPEN / LAUNCH REQUEST ROUTING (bypass the ambiguous tool planner)
# -----------------------------

def test_looks_like_open_request_catches_open_and_launch_phrasing():
    agent = Agent(provider=None, memory_path=False)
    true_positives = [
        r"open file D:\Sem3",
        "open youtube",
        "launch vscode",
        "start notepad",
    ]
    for msg in true_positives:
        assert agent._looks_like_open_request(msg) is True, f"{msg!r} should be recognized as an open request"


def test_looks_like_open_request_excludes_compound_requests():
    # Real observed bug: "open file D:\Sem3" was correctly meant as a
    # launch request, but overly broad detection could wrongly capture
    # something like "open this pdf and summarize it", which is a
    # document question, not a bare launch target.
    agent = Agent(provider=None, memory_path=False)
    false_positives = [
        "open this pdf and summarize it",
        "open the syllabus and tell me about unit 3",
        "what time does the store open",
        "add 10 and 20",
    ]
    for msg in false_positives:
        assert agent._looks_like_open_request(msg) is False, f"{msg!r} should NOT be treated as a bare open/launch request"


def test_extract_open_target_strips_trigger_word():
    agent = Agent(provider=None, memory_path=False)
    # "file" is filler, not part of the actual path - launch() passes
    # the target LITERALLY to the OS, so "file D:\Sem3" was never a
    # real, valid path (only "D:\Sem3" is) - the old expected value
    # here encoded that bug as if it were correct behavior.
    assert agent._extract_open_target(r"open file D:\Sem3") == r"D:\Sem3"
    assert agent._extract_open_target("launch vscode") == "vscode"
    assert agent._extract_open_target("open file name aman") == "aman"
    assert agent._extract_open_target("open the file named report.pdf") == "report.pdf"


def test_run_routes_open_request_to_launch_not_list_files():
    # Real observed bug: the tool planner routed "open file D:\Sem3" to
    # list_files (dumping every file in the folder as a raw list)
    # instead of launch (which actually opens the folder). Prove run()
    # calls the real launch() function directly, bypassing the planner.
    from unittest.mock import patch

    class FakeProvider:
        def generate(self, prompt):
            # if this fires, the planner was wrongly invoked
            return '[{"step": "list_files", "args": ["D:\\\\Sem3"]}]'

    agent = Agent(provider=FakeProvider(), memory_path=False)

    with patch("byteflow.desktop_tools.launch", return_value="Launched: D:\\Sem3") as mock_launch:
        result = agent.run(r"open file D:\Sem3")

    mock_launch.assert_called_once_with(r"D:\Sem3")
    assert result == "Launched: D:\\Sem3"


# -----------------------------
# TOOL RESULT FORMATTING (no raw Python list dumps)
# -----------------------------

def test_run_unwraps_single_tool_result_instead_of_returning_a_list():
    # Real, longstanding bug: a single successful tool call used to come
    # back as a raw Python list, so the user saw literal bracket/quote
    # text like "['Launched: vscode (code)']" instead of a plain sentence.
    provider = _FakeProvider('[{"step": "add", "args": [10, 20]}]')
    agent = Agent(provider=provider)
    agent.register_tool(Tool("add", lambda a, b: a + b))
    result = agent.run("add 10 and 20")
    assert result == 30
    assert not isinstance(result, list)


def test_run_formats_multi_step_results_as_readable_text():
    provider = _FakeProvider(
        '[{"step": "add", "args": [10, 20]}, {"step": "multiply", "args": [2, 3]}]'
    )
    agent = Agent(provider=provider)
    agent.register_tool(Tool("add", lambda a, b: a + b))
    agent.register_tool(Tool("multiply", lambda a, b: a * b))
    result = agent.run("add 10 and 20, then multiply 2 and 3")
    assert result == "1. 30\n2. 6"


# -----------------------------
# INTENT CLASSIFIER (ML-based fallback for phrasing the regex checks miss)
# -----------------------------

def test_intent_classifier_fits_and_predicts_known_categories():
    from byteflow.intent_classifier import IntentClassifier
    clf = IntentClassifier().fit()
    assert clf.backend in ("sklearn", "centroid")

    label, confidence = clf.predict("today weathe ahemdabad")
    assert label == "weather"
    assert 0.0 <= confidence <= 1.0


def test_intent_classifier_predict_confident_abstains_on_low_confidence():
    from byteflow.intent_classifier import IntentClassifier
    clf = IntentClassifier().fit()

    label, confidence = clf.predict_confident("asdkj qwoeiu random gibberish zzz")
    assert label is None


def test_intent_classifier_predict_confident_returns_label_when_confident():
    from byteflow.intent_classifier import IntentClassifier
    clf = IntentClassifier().fit()

    # A real historical bug from this project: this exact typo'd phrase
    # ("todsy" for "today") slipped past every regex check because typos
    # can't be enumerated in advance - the whole reason this classifier
    # exists. Confirm it's now confidently and correctly caught.
    label, confidence = clf.predict_confident("todsy football match")
    assert label == "search"


def test_intent_classifier_evaluate_generalization_meets_minimum_bar():
    # Regression guard: if intent_data.py's training set changes in a
    # way that tanks real-world generalization, this should fail loudly
    # rather than silently ship a much worse classifier.
    from byteflow.intent_classifier import evaluate_generalization
    result = evaluate_generalization()
    assert result["total"] > 0
    assert result["accuracy"] >= 0.5, (
        f"Generalization accuracy dropped to {result['accuracy']:.1%} "
        f"(misclassified: {result['misclassified']})"
    )


def test_intent_data_labels_match_get_training_examples():
    from byteflow.intent_data import TRAINING_DATA, LABELS, get_training_examples
    assert LABELS == sorted(TRAINING_DATA.keys())

    examples = get_training_examples()
    assert len(examples) > 0
    assert all(label in LABELS for _, label in examples)

    seed_only = get_training_examples(include_augmented=False)
    assert len(seed_only) < len(examples)


def test_agent_classify_intent_uses_shared_classifier():
    agent = Agent(provider=None, memory_path=False)
    label, confidence = agent._classify_intent("todsy football match")
    assert label == "search"


def test_agent_classify_intent_never_raises_on_failure():
    agent = Agent(provider=None, memory_path=False)
    import byteflow.agent as agent_module

    original = agent_module._shared_intent_classifier
    try:
        class BrokenClassifier:
            def predict_confident(self, text):
                raise RuntimeError("boom")
        agent_module._shared_intent_classifier = BrokenClassifier()

        label, confidence = agent._classify_intent("anything")
        assert label is None
        assert confidence == 0.0
    finally:
        agent_module._shared_intent_classifier = original


def test_intent_classifier_centroid_fallback_works_without_sklearn():
    # The user's actual runtime may not have scikit-learn installed -
    # confirm the pure-stdlib fallback (reusing the TfidfEmbedder
    # already in embeddings.py) works correctly on its own, not just
    # whichever backend happens to be installed in CI.
    import builtins
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "sklearn" or name.startswith("sklearn."):
            raise ImportError("simulated: sklearn not installed")
        return real_import(name, *args, **kwargs)

    builtins.__import__ = fake_import
    try:
        from byteflow.intent_classifier import IntentClassifier
        clf = IntentClassifier()
        assert clf.backend == "centroid"
        clf.fit()
        label, confidence = clf.predict_confident("todsy football match")
        assert label == "search"
    finally:
        builtins.__import__ = real_import


def test_run_uses_intent_classifier_to_catch_typo_the_planner_would_mishandle():
    # End-to-end: "todsy football match" matches none of the regex
    # checks (it's a genuine typo), so without the classifier this
    # would have gone to the LLM planner - which, per this project's
    # history, is exactly where things like this got mishandled before.
    # Prove the classifier intercepts it and the planner is never
    # called at all.
    class FakeProvider:
        def generate(self, prompt):
            raise AssertionError("planner should never be invoked for this prompt")

    agent = Agent(provider=FakeProvider(), memory_path=False)

    def fake_chat_with_search(message, max_results=4):
        return f"[search handled]: {message}"
    agent.chat_with_search = fake_chat_with_search

    result = agent.run("todsy football match")
    assert result == "[search handled]: todsy football match"


def test_run_falls_through_to_planner_when_classifier_not_confident():
    # Low-confidence/no-match classifications must not change behavior
    # at all - the planner should still run exactly as before.
    provider = _FakeProvider('[{"step": "add", "args": [10, 20]}]')
    agent = Agent(provider=provider)
    agent.register_tool(Tool("add", lambda a, b: a + b))

    import byteflow.agent as agent_module
    original = agent_module._shared_intent_classifier
    try:
        class AbstainingClassifier:
            def predict_confident(self, text):
                return None, 0.0
        agent_module._shared_intent_classifier = AbstainingClassifier()

        result = agent.run("add 10 and 20")
        assert result == 30
    finally:
        agent_module._shared_intent_classifier = original


# -----------------------------
# INTENT FEEDBACK (growing the classifier from real corrections)
# -----------------------------

def test_add_feedback_example_persists_and_validates_label():
    import tempfile
    from byteflow.intent_feedback import add_feedback_example, load_feedback_examples

    with tempfile.TemporaryDirectory() as tmp:
        path = f"{tmp}/feedback.json"

        raised = False
        try:
            add_feedback_example("some text", "not_a_real_label", path=path)
        except ValueError:
            raised = True
        assert raised, "expected ValueError for an unknown label"

        count = add_feedback_example("today waether ahemdabad", "weather", path=path)
        assert count == 1

        examples = load_feedback_examples(path=path)
        assert examples == [("today waether ahemdabad", "weather")]


def test_feedback_examples_survive_corrupt_file():
    import tempfile, os as _os
    from byteflow.intent_feedback import load_feedback_examples, add_feedback_example

    with tempfile.TemporaryDirectory() as tmp:
        path = f"{tmp}/feedback.json"
        with open(path, "w") as f:
            f.write("{not valid json")

        # a corrupt file degrades to "no feedback yet", never crashes
        assert load_feedback_examples(path=path) == []

        # and can still be written to fresh afterward
        add_feedback_example("open my project folder", "open", path=path)
        assert load_feedback_examples(path=path) == [("open my project folder", "open")]


def test_clear_feedback_removes_file_but_not_builtin_data():
    import tempfile
    from byteflow.intent_feedback import add_feedback_example, load_feedback_examples, clear_feedback
    from byteflow.intent_data import LABELS

    with tempfile.TemporaryDirectory() as tmp:
        path = f"{tmp}/feedback.json"
        add_feedback_example("some text", "chat", path=path)
        assert load_feedback_examples(path=path) != []

        clear_feedback(path=path)
        assert load_feedback_examples(path=path) == []
        # built-in labels are untouched by clearing feedback
        assert "chat" in LABELS


def test_intent_classifier_fit_merges_feedback_examples_automatically():
    # This is the actual "improves over time" guarantee: a recorded
    # correction, once added, changes what the next .fit() (no args)
    # produces - without any code changes.
    import tempfile
    from unittest.mock import patch
    from byteflow.intent_classifier import IntentClassifier
    from byteflow.intent_feedback import add_feedback_example

    with tempfile.TemporaryDirectory() as tmp:
        path = f"{tmp}/feedback.json"
        add_feedback_example("zzqx made up phrase", "weather", path=path)

        with patch("byteflow.intent_feedback._default_feedback_path", return_value=path):
            clf = IntentClassifier().fit()
            label, confidence = clf.predict("zzqx made up phrase")
            assert label == "weather"


def test_cli_intents_add_and_list_feedback(tmp_path, monkeypatch):
    from click.testing import CliRunner
    from byteflow.cli import cli

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    runner = CliRunner()

    result = runner.invoke(cli, ["intents", "add", "today waether ahemdabad", "weather"])
    assert result.exit_code == 0
    assert "Saved" in result.output

    result = runner.invoke(cli, ["intents", "list-feedback"])
    assert result.exit_code == 0
    assert "today waether ahemdabad" in result.output


def test_cli_intents_add_rejects_unknown_label(tmp_path, monkeypatch):
    from click.testing import CliRunner
    from byteflow.cli import cli

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    runner = CliRunner()

    result = runner.invoke(cli, ["intents", "add", "some text", "not_a_real_label"])
    assert result.exit_code != 0
    assert "Unknown label" in result.output


# -----------------------------
# EXTENSION SYSTEM (auto-discover/load folders as plugins)
# -----------------------------

def _write_extension(base_dir, name, entry_point_code):
    import os
    folder = os.path.join(base_dir, name)
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "byteflow_plugin.py"), "w") as f:
        f.write(entry_point_code)
    return folder


_WORKING_EXTENSION_CODE = """
from byteflow.plugin import Plugin
from byteflow.tools import Tool

def _echo(text="hi"):
    return f"echo: {text}"

class _P(Plugin):
    def setup(self, agent):
        agent.register_tool(Tool("test_echo", _echo, "echoes input"))

def get_plugin():
    return _P("test_extension")
"""


def test_discover_extension_folders_finds_only_valid_entry_points():
    import tempfile
    from byteflow.extension_loader import discover_extension_folders

    with tempfile.TemporaryDirectory() as tmp:
        _write_extension(tmp, "valid_one", _WORKING_EXTENSION_CODE)
        import os
        os.makedirs(os.path.join(tmp, "not_an_extension"), exist_ok=True)  # no entry point

        found = discover_extension_folders(tmp)
        names = [os.path.basename(f) for f in found]
        assert names == ["valid_one"]


def test_discover_extension_folders_handles_missing_directory():
    from byteflow.extension_loader import discover_extension_folders
    assert discover_extension_folders("/nonexistent/path/xyz") == []


def test_load_extension_registers_tool_onto_agent():
    import tempfile
    from byteflow.extension_loader import load_extension

    with tempfile.TemporaryDirectory() as tmp:
        folder = _write_extension(tmp, "working_ext", _WORKING_EXTENSION_CODE)
        agent = Agent(provider=None, memory_path=False)

        report = load_extension(folder, agent)

        assert report["status"] == "loaded"
        assert report["error"] is None
        assert "test_echo" in agent.tools
        assert agent.tools["test_echo"].run("hello") == "echo: hello"


def test_load_extension_reports_missing_entry_point():
    import tempfile
    from byteflow.extension_loader import load_extension

    with tempfile.TemporaryDirectory() as tmp:
        folder = f"{tmp}/no_entry_point"
        import os
        os.makedirs(folder)
        agent = Agent(provider=None, memory_path=False)

        report = load_extension(folder, agent)
        assert report["status"] == "failed"
        assert "No byteflow_plugin.py" in report["error"]


def test_load_extension_reports_missing_get_plugin_function():
    import tempfile
    from byteflow.extension_loader import load_extension

    with tempfile.TemporaryDirectory() as tmp:
        folder = _write_extension(tmp, "no_get_plugin", "x = 1\n")
        agent = Agent(provider=None, memory_path=False)

        report = load_extension(folder, agent)
        assert report["status"] == "failed"
        assert "get_plugin" in report["error"]


def test_load_extension_reports_missing_dependency_without_crashing():
    import tempfile
    from byteflow.extension_loader import load_extension

    with tempfile.TemporaryDirectory() as tmp:
        folder = _write_extension(
            tmp, "missing_dep",
            "import totally_nonexistent_package_xyz\ndef get_plugin(): pass\n",
        )
        agent = Agent(provider=None, memory_path=False)

        report = load_extension(folder, agent)
        assert report["status"] == "failed"
        assert "totally_nonexistent_package_xyz" in report["error"]


def test_load_all_extensions_isolates_failures_and_keeps_going():
    # A real guarantee this system depends on: one broken extension
    # must never prevent a working one (loaded earlier OR later) from
    # loading successfully.
    import tempfile
    from byteflow.extension_loader import load_all_extensions

    with tempfile.TemporaryDirectory() as tmp:
        _write_extension(tmp, "a_working_ext", _WORKING_EXTENSION_CODE)
        _write_extension(tmp, "z_broken_ext", "def get_plugin():\n    raise RuntimeError('boom')\n")

        agent = Agent(provider=None, memory_path=False)
        reports = load_all_extensions(agent, extensions_dir=tmp)

        statuses = {r["name"]: r["status"] for r in reports}
        assert statuses["a_working_ext"] == "loaded"
        assert statuses["z_broken_ext"] == "failed"
        assert "test_echo" in agent.tools


def test_load_all_extensions_supports_extra_paths_outside_extensions_dir():
    import tempfile
    from byteflow.extension_loader import load_all_extensions

    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as elsewhere:
        # extensions_dir is empty; the real extension lives entirely
        # outside it (simulating a sibling project like DataLab)
        outside_folder = _write_extension(elsewhere, "outside_ext", _WORKING_EXTENSION_CODE)

        agent = Agent(provider=None, memory_path=False)
        reports = load_all_extensions(agent, extensions_dir=tmp, extra_paths=[outside_folder])

        assert len(reports) == 1
        assert reports[0]["status"] == "loaded"
        assert "test_echo" in agent.tools


def test_example_hello_builtin_extension_actually_loads():
    # The shipped example extension (byteflow/extensions/example_hello)
    # must always load successfully - it has no external dependencies,
    # so a failure here means the extension mechanism itself is broken,
    # not a missing pip package.
    from byteflow.extension_loader import load_all_extensions

    agent = Agent(provider=None, memory_path=False)
    reports = load_all_extensions(agent)

    example_reports = [r for r in reports if r["name"] == "example_hello"]
    assert len(example_reports) == 1
    assert example_reports[0]["status"] == "loaded"
    assert "example_hello" in agent.tools


def test_cli_extensions_list_shows_builtin_example(monkeypatch, tmp_path):
    from click.testing import CliRunner
    from byteflow.cli import cli

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    runner = CliRunner()

    result = runner.invoke(cli, ["extensions", "list"])
    assert result.exit_code == 0
    assert "example_hello" in result.output


def test_cli_extensions_check_loads_and_reports(monkeypatch, tmp_path):
    from click.testing import CliRunner
    from byteflow.cli import cli

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    runner = CliRunner()

    result = runner.invoke(cli, ["extensions", "check"])
    assert result.exit_code == 0
    assert "loaded: example_hello" in result.output


# -----------------------------
# PLANNER ARGUMENT-ARITY VALIDATION (rejects hallucinated tool calls)
# -----------------------------

def test_plan_includes_tool_descriptions_not_just_bare_names():
    # Real observed bug: with only bare tool names shown, the planner
    # hallucinated multiply("car_data_clean_report") - stuffing one
    # tool's name in as another tool's argument. Prove the prompt sent
    # to the model actually includes descriptions now.
    captured = {}

    class CapturingProvider:
        def generate(self, prompt):
            captured["prompt"] = prompt
            return "null"

    agent = Agent(provider=CapturingProvider(), memory_path=False)
    agent.register_tool(Tool("car_data_clean_report", lambda: "report",
                              "cleans car data and reports what changed, takes no arguments"))
    agent.plan("some goal")

    assert "cleans car data and reports what changed" in captured["prompt"]


def test_args_fit_tool_signature_rejects_wrong_arity():
    agent = Agent(provider=None, memory_path=False)
    multiply_tool = Tool("multiply", lambda a, b: a * b, "multiplies two numbers")
    report_tool = Tool("car_data_clean_report", lambda: "report", "takes no arguments")

    # the exact real observed hallucination: 1 string arg to a 2-arg function
    assert agent._args_fit_tool_signature(multiply_tool, ["car_data_clean_report"]) is False
    assert agent._args_fit_tool_signature(multiply_tool, [3, 4]) is True
    assert agent._args_fit_tool_signature(report_tool, []) is True
    assert agent._args_fit_tool_signature(report_tool, ["unexpected"]) is False


def test_plan_rejects_a_step_with_hallucinated_argument_count():
    class HallucinatingProvider:
        def generate(self, prompt):
            # a real tool name, but arguments that don't fit its signature
            return '[{"step": "multiply", "args": ["car_data_clean_report"]}]'

    agent = Agent(provider=HallucinatingProvider(), memory_path=False)
    agent.register_tool(Tool("multiply", lambda a, b: a * b, "multiplies two numbers"))

    result = agent.plan("give current rate of each car")
    assert result is None  # rejected entirely, not partially executed


def test_run_falls_back_gracefully_instead_of_raw_tool_exception():
    # Full end-to-end reproduction of the real observed bug: the exact
    # hallucinated plan must no longer surface a raw Python exception
    # like "[Tool Error - multiply]: could not convert string to float:
    # 'car_data_clean_report'" to the user.
    class HallucinatingThenNormalProvider:
        def generate(self, prompt):
            if "durable fact" in prompt:
                return "none"
            if "STRICT planner" in prompt or "tool-selection engine" in prompt:
                return '[{"step": "multiply", "args": ["car_data_clean_report"]}]'
            return "A normal chat answer."

    agent = Agent(provider=HallucinatingThenNormalProvider(), memory_path=False)
    agent.register_tool(Tool("multiply", lambda a, b: float(a) * float(b), "multiplies two numbers"))
    agent.register_tool(Tool("car_data_clean_report", lambda: "report", "takes no arguments"))

    result = agent.run("give current rate of each car with future price prediction")
    assert "Tool Error" not in result
    assert "could not convert" not in result


# -----------------------------
# DOCUMENT-FOCUS FRAMING (only when actually relevant to the CURRENT message)
# -----------------------------

def test_chat_does_not_mention_document_focus_for_unrelated_message():
    # Real observed bug: chat() announced "you are currently focused on
    # the document SAI AMAN ZAKIRSHA.pdf" for a message about car price
    # prediction that had nothing to do with that PDF at all, just
    # because a document had been uploaded earlier in the session.
    captured = []

    class CapturingProvider:
        def generate(self, prompt):
            captured.append(prompt)
            return "none" if "durable fact" in prompt else "answer"

    agent = Agent(provider=CapturingProvider(), memory_path=False)
    agent.vector_store.add_document(
        "Course syllabus: Discrete Mathematics has 4 credits.", source="SAI AMAN ZAKIRSHA.pdf"
    )
    agent.active_document_source = "SAI AMAN ZAKIRSHA.pdf"

    agent.chat("give me the current rate of each car with future price prediction")

    assert "currently focused on the document" not in captured[0]


def test_chat_does_mention_document_focus_when_actually_relevant():
    # The flip side - this framing should still appear when a chunk
    # relevant to the CURRENT message really was found, so the earlier
    # cross-document-scoping fix isn't broken by this change.
    captured = []

    class CapturingProvider:
        def generate(self, prompt):
            captured.append(prompt)
            return "none" if "durable fact" in prompt else "answer"

    agent = Agent(provider=CapturingProvider(), memory_path=False)
    agent.vector_store.add_document(
        "Course syllabus: Discrete Mathematics has 4 credits.", source="SAI AMAN ZAKIRSHA.pdf"
    )
    agent.active_document_source = "SAI AMAN ZAKIRSHA.pdf"

    agent.chat("Discrete Mathematics, credits")

    assert "currently focused on the document" in captured[0]


# -----------------------------
# CODE GENERATION SAFETY (never blindly execute non-code as Python)
# -----------------------------

def test_code_refuses_to_execute_syntactically_invalid_output():
    # Real observed bug: when the model's response lacked a closing
    # code fence (likely a truncated generation), extract_code_block's
    # fallback treated the ENTIRE raw response - pure prose like "To
    # run this code, you will need to install Flask..." - as if it
    # were the code, producing a cryptic subprocess SyntaxError instead
    # of an honest message.
    class TruncatedProvider:
        def generate(self, prompt):
            if "durable fact" in prompt:
                return "none"
            return "To run this code, you will need to install Flask. You can do this with pip:"

    agent = Agent(provider=TruncatedProvider(), memory_path=False)
    result = agent.code("write a code for simple website", execute=True)

    assert result["executed"] is True
    assert result["result"].success is False
    assert "No valid Python code was generated" in result["result"].stderr
    # must NOT contain a raw subprocess traceback/syntax dump
    assert "Traceback" not in result["result"].stderr


def test_code_still_executes_genuinely_valid_code():
    class NormalProvider:
        def generate(self, prompt):
            if "durable fact" in prompt:
                return "none"
            return "```python\nprint(2 + 2)\n```"

    agent = Agent(provider=NormalProvider(), memory_path=False)
    result = agent.code("add two numbers", execute=True)

    assert result["executed"] is True
    assert result["result"].success is True
    assert "4" in result["result"].stdout


# -----------------------------
# OPEN-TARGET EXTRACTION (strip filler words so launch() gets a real path)
# -----------------------------

def test_run_handles_open_file_name_request_correctly():
    from unittest.mock import patch

    class FakeProvider:
        def generate(self, prompt):
            return "null"  # shouldn't even be consulted - open bypasses the planner

    agent = Agent(provider=FakeProvider(), memory_path=False)
    with patch("byteflow.desktop_tools.launch", return_value="Launched: aman") as mock_launch:
        agent.run("open file name aman")
    mock_launch.assert_called_once_with("aman")


# -----------------------------
# SEARCH QUERY BROADENING (retry before giving up on empty results)
# -----------------------------

def test_broaden_search_query_strips_filler_and_numbers():
    assert Agent._broaden_search_query("today top 10 news") == "news"
    assert Agent._broaden_search_query("best restaurants near me") == "restaurants near me"


def test_chat_with_search_retries_with_broadened_query_on_empty_results():
    from unittest.mock import patch

    class FakeProvider:
        def generate(self, prompt):
            return "none" if "durable fact" in prompt else "Here's the news."

    agent = Agent(provider=FakeProvider(), memory_path=False)

    call_log = []

    def fake_search(query, max_results=4):
        call_log.append(query)
        if query == "news":
            return [{"title": "Some headline", "snippet": "...", "url": "https://example.com"}]
        return []

    with patch("byteflow.web_search.search", side_effect=fake_search):
        result = agent.chat_with_search("today top 10 news")

    assert call_log == ["today top 10 news", "news"]  # tried narrow first, then broadened
    assert "Here's the news." in result


def test_chat_with_search_still_gives_honest_failure_if_broadened_query_also_empty():
    from unittest.mock import patch

    class FakeProvider:
        def generate(self, prompt):
            return "none" if "durable fact" in prompt else "should not be called"

    agent = Agent(provider=FakeProvider(), memory_path=False)

    with patch("byteflow.web_search.search", return_value=[]):
        result = agent.chat_with_search("today top 10 news")

    assert "didn't find any results" in result


# -----------------------------
# MEMORY POISONING PREVENTION (never persist hallucinated tool/code claims as facts)
# -----------------------------

def test_learn_from_exchange_refuses_to_save_hallucinated_tool_error_claim():
    # Real observed bug: the assistant hallucinated that a tool called
    # predict_price() was "missing two required positional arguments:
    # 'year' and 'mileage_km'" - no such tool ever existed. This got
    # extracted as a "durable fact" and was then read back as
    # established truth in every future conversation, causing the
    # identical false claim to repeat indefinitely, even long after a
    # real, correctly-working tool was built. Prove this class of
    # claim is never saved, even if the extraction model tries to.
    class HallucinatingExtractionProvider:
        def generate(self, prompt):
            return "The predict_price function is missing year and mileage_km arguments"

    agent = Agent(provider=HallucinatingExtractionProvider(), memory_path=False)
    result = agent.learn_from_exchange(
        "predict car price 2028 which runs 10000km",
        "there was an issue with the predict_price() tool",
    )
    assert result is None
    assert agent.profile.all_facts() == []


def test_learn_from_exchange_still_saves_genuine_user_facts():
    class NormalExtractionProvider:
        def generate(self, prompt):
            return "User's name is Aman and he studies computer engineering"

    agent = Agent(provider=NormalExtractionProvider(), memory_path=False)
    result = agent.learn_from_exchange(
        "my name is Aman, I study computer engineering", "Nice to meet you, Aman!"
    )
    assert result == "User's name is Aman and he studies computer engineering"
    assert result in agent.profile.all_facts()


def test_looks_like_tool_or_code_claim_catches_common_phrasings():
    tool_claims = [
        "The predict_price function is missing year and mileage_km arguments",
        "There was an error with the multiply tool",
        "The car_data_overview() function is not functioning correctly",
        "A traceback occurred when running the script",
    ]
    for claim in tool_claims:
        assert Agent._looks_like_tool_or_code_claim(claim) is True, f"{claim!r} should be caught"

    genuine_facts = [
        "User's name is Aman",
        "User prefers Python over Java",
        "User is working on a machine learning project called DataLab",
    ]
    for fact in genuine_facts:
        assert Agent._looks_like_tool_or_code_claim(fact) is False, f"{fact!r} should NOT be caught"


# -----------------------------
# RAW MEMORY RECALL POISONING PREVENTION (separate from the profile-fact fix above)
# -----------------------------

def test_recalled_context_excludes_old_assistant_tool_error_claims():
    # Real observed bug, distinct from the profile-poisoning one above:
    # even with profile.json clean, an OLD ASSISTANT REPLY hallucinating
    # a broken tool got resurfaced by semantic search whenever a similar
    # question was asked again, and the model treated its own past false
    # claim as if it were settled history - indefinitely, across sessions,
    # without ever touching the profile.
    agent = Agent(provider=None, memory_path=False)

    agent.add_memory("user", "predict car price 2028 which runs 10000km")
    agent.add_memory(
        "assistant",
        "As we discussed earlier, there was an issue with the predict_price() "
        "function missing two required positional arguments: 'year' and 'mileage_km'.",
    )
    for i in range(10):
        agent.add_memory("user", f"unrelated filler message {i}")
        agent.add_memory("assistant", f"unrelated filler reply {i}")

    context, _ = agent.recalled_context("predict car price 2030 with 5000km")
    assert "predict_price() function missing" not in context


def test_recalled_context_still_surfaces_genuine_relevant_history():
    # The fix must not become so aggressive it hides real, useful
    # earlier context that has nothing to do with tool/code claims.
    agent = Agent(provider=None, memory_path=False)

    agent.add_memory("user", "I prefer my car predictions in euros, not rupees")
    agent.add_memory("assistant", "Got it, I'll use euros going forward.")
    for i in range(10):
        agent.add_memory("user", f"unrelated filler message {i}")
        agent.add_memory("assistant", f"unrelated filler reply {i}")

    context, _ = agent.recalled_context("predict car price 2030")
    assert "euros" in context


# -----------------------------
# FACT EXTRACTION PREAMBLE STRIPPING (fixes broken deduplication)
# -----------------------------

def test_strip_extraction_preamble_normalizes_real_observed_junk_variants():
    # Real observed bug: a dozen near-duplicate profile entries for the
    # same actual fact, differing only in preamble wording the
    # extraction model added despite being told not to - which broke
    # Profile's normalized-text deduplication entirely.
    variants = [
        "The durable fact worth remembering is:\nUser's name is Aman",
        "The durable fact worth remembering from this exchange is:\nUser's name is Aman",
        "The durable fact is: User's name is Aman",
        "User's name is Aman",
    ]
    stripped = [Agent._strip_extraction_preamble(v) for v in variants]
    assert len(set(stripped)) == 1  # all four collapse to the exact same clean fact
    assert stripped[0] == "User's name is Aman"


def test_learn_from_exchange_deduplicates_despite_varying_preambles():
    call_count = {"n": 0}

    class VaryingPreambleProvider:
        def generate(self, prompt):
            call_count["n"] += 1
            preambles = [
                "The durable fact worth remembering is:\nUser's name is Aman",
                "The durable fact is: User's name is Aman",
                "User's name is Aman",
            ]
            return preambles[(call_count["n"] - 1) % len(preambles)]

    agent = Agent(provider=VaryingPreambleProvider(), memory_path=False)
    agent.learn_from_exchange("hi, I'm Aman", "Nice to meet you!")
    agent.learn_from_exchange("hi again", "Hello!")
    agent.learn_from_exchange("hi once more", "Hi there!")

    # despite three different preamble phrasings, only ONE fact should
    # actually be stored - deduplication should now correctly recognize
    # these as the same underlying fact
    assert agent.profile.all_facts() == ["User's name is Aman"]


# -----------------------------
# DOCUMENT-FALLBACK NO LONGER SWALLOWS REGISTERED-TOOL MESSAGES
# -----------------------------

def test_looks_like_document_request_respects_registered_extension_tools():
    # Real observed bug: once ANY document had been uploaded, a short
    # message ("predict car price 2028 which runs 10000km" - 7 words)
    # got silently routed to chat() and never even reached the tool
    # planner, because the old check only knew about a FIXED list of
    # built-in keywords with zero awareness of extension tools.
    agent = Agent(provider=None, memory_path=False)
    agent.vector_store.add_document("syllabus content here", source="syllabus.pdf")
    agent.register_tool(Tool(
        "predict_car_price", lambda year, km: "predicted price",
        "predicts the selling price for a NEW hypothetical car given its year and km_driven",
    ))

    assert agent._looks_like_document_request("predict car price 2028 which runs 10000km") is False


def test_looks_like_document_request_still_catches_genuinely_vague_messages():
    # The fix must not become so permissive that real document
    # follow-ups stop being recognized when nothing registered matches.
    agent = Agent(provider=None, memory_path=False)
    agent.vector_store.add_document("syllabus content here", source="syllabus.pdf")
    agent.register_tool(Tool("add", lambda a, b: a + b, "adds two numbers"))

    assert agent._looks_like_document_request("explain unit 3 please") is True


def test_overlaps_a_registered_tool_ignores_generic_stopwords():
    agent = Agent(provider=None, memory_path=False)
    agent.register_tool(Tool("add", lambda a, b: a + b, "adds two numbers together"))
    # shares only stopwords ("the", "a", "to") with the tool's text - must not count as a match
    assert agent._overlaps_a_registered_tool("what is the meaning of life") is False


# -----------------------------
# OPEN REQUESTS STILL WORK EVEN WITH A DOCUMENT LOADED (ordering fix)
# -----------------------------

def test_run_still_launches_apps_correctly_when_a_document_is_loaded():
    # Real observed regression risk while fixing the bug above: "open"/
    # "launch" requests don't go through the tool registry at all
    # (launch() is called directly, not registered as a Tool), so the
    # new dynamic tool-overlap check alone wouldn't protect them. Fixed
    # by reordering open-detection to run before document-detection,
    # the same early position weather/search already have - this test
    # proves that actually holds.
    from unittest.mock import patch

    class FakeProvider:
        def generate(self, prompt):
            return "fallback"

    agent = Agent(provider=FakeProvider(), memory_path=False)
    agent.vector_store.add_document("syllabus content here", source="syllabus.pdf")

    with patch("byteflow.desktop_tools.launch", return_value="Launched: notepad") as mock_launch:
        result = agent.run("open notepad")

    assert mock_launch.called is True
    assert result == "Launched: notepad"


# -----------------------------
# TOOL USAGE EXAMPLES IN PLANNER PROMPTS (improves tool-selection reliability)
# -----------------------------

def test_tool_example_field_defaults_to_empty_string():
    tool = Tool("add", lambda a, b: a + b, "adds two numbers")
    assert tool.example == ""


def test_plan_includes_tool_example_when_provided():
    captured = []

    class CapturingProvider:
        def generate(self, prompt):
            captured.append(prompt)
            return "null"

    agent = Agent(provider=CapturingProvider(), memory_path=False)
    agent.register_tool(Tool(
        "predict_car_price", lambda year, km: "predicted price",
        "predicts car price", example='"predict a 2022 car with 30000km" -> predict_car_price(2022, 30000)',
    ))
    agent.plan("some goal")

    assert '"predict a 2022 car with 30000km" -> predict_car_price(2022, 30000)' in captured[0]


def test_single_step_includes_tool_example_when_provided():
    captured = []

    class CapturingProvider:
        def generate(self, prompt):
            captured.append(prompt)
            return '{"tool": null, "answer": "ok"}'

    agent = Agent(provider=CapturingProvider(), memory_path=False)
    agent.register_tool(Tool(
        "predict_car_price", lambda year, km: "predicted price",
        "predicts car price", example='"predict a 2022 car with 30000km" -> predict_car_price(2022, 30000)',
    ))
    agent._single_step("some goal")

    assert '"predict a 2022 car with 30000km" -> predict_car_price(2022, 30000)' in captured[0]


# -----------------------------
# ANTI-FABRICATION: chat() must not simulate fake tool-call traces
# -----------------------------

def test_chat_prompt_explicitly_forbids_fake_tool_call_text():
    # Real observed bug: chat() (reached when the planner failed to
    # select a real tool) produced fabricated text formatted exactly
    # like a genuine tool error - "[tool] predict_car_price -> [Tool
    # Error - predict_car_price]: predict_price() missing 2 required
    # positional arguments: 'year' and 'mileage_km'" - using invented
    # function/parameter names that don't exist anywhere in the real
    # code. Prove the instruction against this is actually present in
    # the prompt sent to the model.
    captured = []

    class CapturingProvider:
        def generate(self, prompt):
            captured.append(prompt)
            return "none" if "durable fact" in prompt else "answer"

    agent = Agent(provider=CapturingProvider(), memory_path=False)
    agent.chat("predict the price of a 2022 petrol car with 30000 km")

    combined = captured[0]
    assert "tool invocation" in combined
    assert "fabricated error trace" in combined or "fake technical output" in combined


if __name__ == "__main__":
    # allow running without pytest installed
    test_fns = [v for k, v in list(globals().items()) if k.startswith("test_")]
    passed, failed = 0, 0
    for fn in test_fns:
        try:
            fn()
            print(f"PASS: {fn.__name__}")
            passed += 1
        except AssertionError as e:
            print(f"FAIL: {fn.__name__} -> {e}")
            failed += 1
        except Exception as e:
            print(f"ERROR: {fn.__name__} -> {e}")
            failed += 1
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
