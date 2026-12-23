"""Streaming hides the thinking of a reasoning model, however its tags are split."""

import pytest

from app.providers.llm import _without_thinking

TEXT = "<think>plan a < b</think>Two days<think>more</think> before.<think>never closed"


@pytest.mark.parametrize("size", range(1, 12))
def test_thinking_never_reaches_the_reader(size: int):
    pieces = [TEXT[i : i + size] for i in range(0, len(TEXT), size)]
    assert "".join(_without_thinking(pieces)) == "Two days before."


@pytest.mark.parametrize("size", range(1, 6))
def test_a_text_that_only_looks_like_a_tag_is_complete(size: int):
    text = "if a <b then <thin</think> <"
    pieces = [text[i : i + size] for i in range(0, len(text), size)]
    assert "".join(_without_thinking(pieces)) == text
