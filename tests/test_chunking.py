"""
Unit tests for M1 Core Foundation:
- Structure- & table-aware chunking (app/core/chunking.py)
- Wave 3 Settings defaults (app/core/config.py)
- RAGStageTimings Wave 3 telemetry fields (app/domain/schemas/rag.py)
- LLMClient non-abstract PDF cache defaults & PDFCacheExpiredError (app/domain/interfaces/llm.py)
"""

import asyncio
from typing import AsyncIterator, List, Optional, Type, TypeVar
from pydantic import BaseModel
import pytest

from app.core.chunking import (
    HeadingBlock,
    ProseBlock,
    TableBlock,
    _parse_blocks,
    chunk_by_chars,
    chunk_by_words,
    chunk_text_structural,
)
from app.core.config import Settings
from app.domain.interfaces.llm import LLMClient, PDFCacheExpiredError
from app.domain.schemas.rag import RAGStageTimings

T = TypeVar("T", bound=BaseModel)


class _MinimalLLMSubclass(LLMClient):
    """Implements only the 5 @abstractmethods to verify backward compatibility."""

    async def generate_stream(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: Optional[float] = None,
    ) -> AsyncIterator[str]:
        yield "stream"

    async def generate_text(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: Optional[float] = None,
    ) -> str:
        return "text"

    async def generate_structured(
        self,
        prompt: str,
        response_schema: Type[T],
        system_prompt: Optional[str] = None,
    ) -> T:
        return response_schema.model_validate({})

    async def generate_multimodal_stream(
        self,
        prompt: str,
        file_bytes: bytes,
        mime_type: str = "application/pdf",
        system_prompt: Optional[str] = None,
    ) -> AsyncIterator[str]:
        yield "mm"

    async def get_embeddings(
        self,
        texts: List[str],
        batch_size: Optional[int] = None,
        task_type: Optional[str] = None,
        title: Optional[str] = None,
    ) -> List[List[float]]:
        return [[0.1, 0.2] for _ in texts]


def test_empty_and_validation_cases():
    assert chunk_text_structural("") == []
    assert chunk_text_structural("   \n\t\r\n  ") == []
    assert chunk_by_words("", chunk_size=10, overlap=2) == []
    assert chunk_by_chars("   ", chunk_size=50, overlap=10) == []

    with pytest.raises(ValueError):
        chunk_text_structural("hello world", unit="tokens")  # type: ignore[arg-type]

    # Clamping: overlap >= chunk_size and chunk_size < 1 must not raise or loop infinitely
    chunks = chunk_by_words("alpha beta gamma delta", chunk_size=2, overlap=99)
    assert len(chunks) >= 2
    assert all(len(c.split()) <= 2 for c in chunks)

    tiny = chunk_by_words("one two three", chunk_size=0, overlap=-5)
    assert tiny == ["one", "two", "three"]


def test_word_budget_chunking_with_prose_overlap():
    p1 = " ".join([f"w{i}" for i in range(1, 13)])  # 12 words
    p2 = " ".join([f"p{i}" for i in range(1, 11)])  # 10 words
    text = f"{p1}\n\n{p2}"

    chunks = chunk_by_words(text, chunk_size=14, overlap=4)
    assert len(chunks) == 2
    assert chunks[0] == p1
    # Trailing 4 words of p1 carried into p2
    assert chunks[1].startswith("w9 w10 w11 w12")
    assert "p1" in chunks[1] and "p10" in chunks[1]
    assert all(len(c.split()) <= 14 for c in chunks)


def test_oversized_prose_sentence_and_word_splitting_with_overlap():
    # Multi-sentence oversized paragraph
    sentences = " ".join(f"Sentence number {i} reports steady revenue growth." for i in range(1, 9))
    chunks = chunk_by_words(sentences, chunk_size=16, overlap=4)
    assert len(chunks) >= 3
    assert all(len(c.split()) <= 16 for c in chunks)
    # Verify overlap between consecutive chunks
    for prev_chunk, next_chunk in zip(chunks, chunks[1:]):
        prev_tail = prev_chunk.split()[-4:]
        assert any(word in next_chunk.split()[:6] for word in prev_tail)

    # Single massive sentence without punctuation -> word slicing fallback
    single_run = " ".join(f"tok{i}" for i in range(30))
    word_chunks = chunk_by_words(single_run, chunk_size=10, overlap=3)
    assert len(word_chunks) == 4
    assert all(len(c.split()) <= 10 for c in word_chunks)
    assert word_chunks[1].split()[:3] == word_chunks[0].split()[-3:]


def test_char_budget_chunking_with_overlap():
    p1 = "Alpha revenue rose by twenty percent year over year in FY25."
    p2 = "Beta operating margins expanded due to lower raw material costs."
    p3 = "Gamma free cash flow reached record highs across all core segments."
    text = f"{p1}\n\n{p2}\n\n{p3}"

    chunks = chunk_by_chars(text, chunk_size=85, overlap=20)
    assert len(chunks) >= 3
    assert all(len(c) <= 85 for c in chunks)

    # Very long single sentence exceeding char budget
    long_sentence = " ".join(f"segment{i}" for i in range(25))
    char_chunks = chunk_by_chars(long_sentence, chunk_size=60, overlap=15)
    assert len(char_chunks) >= 4
    assert all(len(c) <= 60 for c in char_chunks)


def test_heading_and_paragraph_splitting_avoids_stranding_headings():
    intro = " ".join(f"intro{i}" for i in range(12))
    body = " ".join(f"margin{i}" for i in range(10))
    text = f"# Overview\n\n{intro}\n\n## Margin Expansion\n\n{body}"

    # chunk_size=16 fits "# Overview" + intro (14 words), but adding "## Margin Expansion" + body would overflow.
    # "## Margin Expansion" must NOT be stranded at the end of chunk 0; it must stay with body in chunk 1.
    chunks = chunk_by_words(text, chunk_size=16, overlap=4)
    assert len(chunks) == 2
    assert chunks[0].startswith("# Overview")
    assert "## Margin Expansion" not in chunks[0]
    assert chunks[1].startswith("## Margin Expansion")
    assert "margin9" in chunks[1]
    # No prose overlap injected before a Markdown heading
    assert "intro11" not in chunks[1]


def test_parse_blocks_trafilatura_heading_followed_by_single_newline_table():
    doc = (
        "Quarterly commentary highlights steady demand.\r\n\r\n"
        "### Extracted Data Tables:\r\n"
        "| Quarter | Revenue | EBITDA |\r\n"
        "| --- | --- | --- |\r\n"
        "| Q1 FY25 | 1,200 | 300 |\r\n"
        "| Q2 FY25 | 1,350 | 340 |\r\n"
    )
    blocks = _parse_blocks(doc)
    assert isinstance(blocks[0], ProseBlock)
    assert isinstance(blocks[1], HeadingBlock)
    assert blocks[1].text == "### Extracted Data Tables:"
    assert isinstance(blocks[2], TableBlock)
    assert blocks[2].header_line == "| Quarter | Revenue | EBITDA |"
    assert blocks[2].separator_line == "| --- | --- | --- |"
    assert len(blocks[2].data_rows) == 2


def test_compact_table_kept_intact_including_trafilatura_format():
    prose = " ".join(f"context{i}" for i in range(18))
    table = (
        "### Extracted Data Tables:\n"
        "| Metric | FY24 | FY25 |\n"
        "| --- | --- | --- |\n"
        "| Revenue | 100 | 125 |\n"
        "| PAT | 15 | 22 |"
    )
    text = f"{prose}\n\n{table}"

    # Table + heading is ~28 words; chunk_size=35 keeps prose in chunk 0 and compact table intact in chunk 1
    chunks = chunk_by_words(text, chunk_size=35, overlap=5)
    assert len(chunks) == 2
    assert chunks[0] == prose
    assert "### Extracted Data Tables:" in chunks[1]
    assert "| Metric | FY24 | FY25 |" in chunks[1]
    assert "| Revenue | 100 | 125 |" in chunks[1]
    assert "| PAT | 15 | 22 |" in chunks[1]


def test_no_table_overlap_leaked_into_following_prose():
    table = (
        "| ColA | ColB |\n"
        "| --- | --- |\n"
        "| 10 | 20 |\n"
        "| 30 | 40 |"
    )
    trailing_prose = "Management expects demand recovery in the second half of the fiscal year."
    text = f"{table}\n\n{trailing_prose}"

    chunks = chunk_by_words(text, chunk_size=22, overlap=5)
    assert len(chunks) == 2
    assert chunks[0] == table
    assert chunks[1] == trailing_prose
    assert "|" not in chunks[1]


def test_oversized_table_splits_by_row_with_repeated_header_and_no_prose_overlap():
    preceding_prose = "Consolidated segment revenue remained resilient across domestic markets."
    rows = "\n".join(f"| Segment_{i} | {100 + i} | {20 + i}% |" for i in range(1, 9))
    text = (
        f"{preceding_prose}\n\n"
        "| Segment | Revenue | Margin |\n"
        "| --- | --- | --- |\n"
        f"{rows}"
    )

    chunks = chunk_by_words(text, chunk_size=30, overlap=6)
    assert len(chunks) >= 3
    assert chunks[0] == preceding_prose

    table_chunks = chunks[1:]
    all_rows_seen: List[str] = []
    for tc in table_chunks:
        lines = tc.splitlines()
        assert lines[0] == "| Segment | Revenue | Margin |"
        assert lines[1] == "| --- | --- | --- |"
        assert "resilient" not in tc  # No prose overlap prepended onto table chunks
        assert "markets." not in tc
        all_rows_seen.extend(lines[2:])

    assert len(all_rows_seen) == 8
    assert "| Segment_1 | 101 | 21% |" in all_rows_seen
    assert "| Segment_8 | 108 | 28% |" in all_rows_seen


def test_oversized_table_char_budget_and_single_oversized_row():
    rows = "\n".join(f"| Company_{i} | {1000 + i} Cr | {15 + i}.5% |" for i in range(1, 7))
    text = (
        "### Extracted Data Tables:\n"
        "| Company | Revenue | Margin |\n"
        "| --- | --- | --- |\n"
        f"{rows}"
    )
    chunks = chunk_by_chars(text, chunk_size=140, overlap=30)
    assert len(chunks) >= 3

    # Every continuation chunk (index >= 1) starts cleanly with table header + separator at lines 0 and 1
    for cont in chunks[1:]:
        lines = cont.splitlines()
        assert lines[0] == "| Company | Revenue | Margin |"
        assert lines[1] == "| --- | --- | --- |"

    # Single data row exceeding chunk_size must still emit once and terminate cleanly
    huge_row_table = (
        "| Key | Details |\n"
        "| --- | --- |\n"
        "| R1 | " + " ".join(f"item{i}" for i in range(25)) + " |\n"
        "| R2 | small |"
    )
    huge_chunks = chunk_by_words(huge_row_table, chunk_size=12, overlap=3)
    assert len(huge_chunks) == 2
    assert huge_chunks[0].splitlines()[0] == "| Key | Details |"
    assert huge_chunks[1].splitlines()[0] == "| Key | Details |"
    assert huge_chunks[1].splitlines()[1] == "| --- | --- |"
    assert "| R2 | small |" in huge_chunks[1]


def test_wave3_settings_defaults():
    cfg = Settings(_env_file=None)
    assert cfg.ENABLE_CONTEXTUAL_FILING_SUMMARIES is False
    assert cfg.PDF_CONTEXT_CACHE_ENABLED is True
    assert cfg.PDF_CONTEXT_CACHE_MIN_BYTES == 100_000
    assert cfg.PDF_CONTEXT_CACHE_TTL_SECONDS == 1800


def test_rag_stage_timings_wave3_fields():
    t1 = RAGStageTimings()
    t2 = RAGStageTimings()
    assert t1.out_of_range_citations == []
    assert t1.market_data_grounded is False
    assert t1.abstention_detected is False

    # Ensure default_factory creates independent list per instance
    t1.out_of_range_citations.append(9)
    assert t2.out_of_range_citations == []

    populated = RAGStageTimings(
        out_of_range_citations=[4, 7],
        market_data_grounded=True,
        abstention_detected=True,
    )
    assert populated.out_of_range_citations == [4, 7]
    assert populated.market_data_grounded is True
    assert populated.abstention_detected is True


def test_llm_client_concrete_pdf_cache_defaults():
    client = _MinimalLLMSubclass()

    async def _run():
        cache_id = await client.get_or_create_pdf_cache(b"%PDF-1.4 dummy")
        assert cache_id is None

        with pytest.raises(PDFCacheExpiredError):
            async for _ in client.generate_cached_multimodal_stream("Summarize", "cachedContents/abc"):
                pass

    asyncio.run(_run())
