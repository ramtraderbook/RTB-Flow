import gzip
import json
import logging

import pytest

from backend.generator.llm_designer.transcript import (
    append_transcript,
    read_transcript,
    variable_messages,
)
from backend.llm.base import LLMMessage, LLMRole


def test_append_and_read_gzip_jsonl_and_filter(tmp_path):
    first = {"iteration": 1, "phase": "designer", "response": "hola"}
    second = {"iteration": 2, "phase": "planner", "response": "mundo"}
    append_transcript(tmp_path, "llm_123", first)
    append_transcript(tmp_path, "llm_123", second)
    path = tmp_path / "llm_transcripts" / "llm_123.jsonl.gz"
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        assert [json.loads(line) for line in stream] == [first, second]
    assert read_transcript(tmp_path, "llm_123") == [first, second]
    assert read_transcript(tmp_path, "llm_123", iteration=2) == [second]


def test_variable_messages_remove_system_and_catalog_blocks():
    messages = [
        LLMMessage(LLMRole.SYSTEM, "system secret"),
        LLMMessage(LLMRole.USER, 'brief\nAllowed catalog: {"key": "catalog secret"}\nEnabled archetypes: ["a"]\nDirection: LONG\nValidation feedback: []'),
        LLMMessage(LLMRole.ASSISTANT, "answer"),
        LLMMessage(LLMRole.USER, "next\n<CATALOG>catalog secret</CATALOG>\nfeedback"),
    ]
    result = variable_messages(messages, "system secret", [("<CATALOG>", "</CATALOG>")])
    assert result == [
        {"role": "user", "content": 'brief\nEnabled archetypes: ["a"]\nDirection: LONG\nValidation feedback: []'},
        {"role": "assistant", "content": "answer"},
        {"role": "user", "content": "next\n\nfeedback"},
    ]


def test_oversized_fields_are_truncated_including_nested_messages(tmp_path):
    append_transcript(tmp_path, "llm_123", {"iteration": 1, "response": "é" * 70000, "messages": [{"role": "user", "content": "x" * 70000}]})
    result = read_transcript(tmp_path, "llm_123")[0]
    for value in (result["response"], result["messages"][0]["content"]):
        assert len(value.encode("utf-8")) <= 65536
        assert value.endswith("[truncated]")


def test_write_failure_is_fail_soft_and_warns_once(tmp_path, caplog):
    root = tmp_path / "not_a_directory"
    root.write_text("file", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        assert append_transcript(root, "llm_123", {"iteration": 1}) is None
    assert len(caplog.records) == 1
    assert caplog.records[0].levelno == logging.WARNING


@pytest.mark.parametrize("run_id", ["../x", "/absolute", "a/b", r"a\b", "..", "", "C:foo"])
def test_invalid_run_id_rejected(tmp_path, run_id):
    with pytest.raises(ValueError):
        append_transcript(tmp_path, run_id, {})
    with pytest.raises(ValueError):
        read_transcript(tmp_path, run_id)
