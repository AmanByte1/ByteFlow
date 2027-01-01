import pytest

from byteflow.memory_commands import dispatch_user_memory_command
from byteflow.saved_memory import SavedMemoryStore


def test_explicit_command_flow(tmp_path):
    store = SavedMemoryStore(tmp_path / "memory.db")
    dispatch = lambda text: dispatch_user_memory_command(text, store)
    a = dispatch("Remember language = Hinglish")
    b = dispatch("remember project ByteFlow: model = Ollama")
    assert a.records[0].scope == "global"
    assert b.records[0].kind == "project_fact"
    assert b.records[0].scope == "ByteFlow"
    assert dispatch("show saved memory").records == a.records + b.records
    assert dispatch(f"forget memory {b.records[0].id}").deleted is True
    assert dispatch(f"forget memory {b.records[0].id}").deleted is False
    assert dispatch("show saved memory").records == a.records


@pytest.mark.parametrize("text", [
    "Can you remember my preference?",
    "the phrase 'remember language = Hindi' is an example",
    "remember project ByteFlow model=Ollama",
    "forget memory",
    "forget memory 1 please",
    "remember key=first\nforget memory 1",
])
def test_ordinary_or_malformed_text_does_not_mutate(text, tmp_path):
    store = SavedMemoryStore(tmp_path / "memory.db")
    assert dispatch_user_memory_command(text, store) is None
    assert store.list() == []


def test_out_of_range_id_and_invalid_value(tmp_path):
    store = SavedMemoryStore(tmp_path / "memory.db")
    with pytest.raises(ValueError):
        dispatch_user_memory_command("forget memory " + "9" * 20, store)
    with pytest.raises(ValueError):
        dispatch_user_memory_command("remember x=" + "x" * 2001, store)
    assert store.list() == []
