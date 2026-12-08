"""
Structure- and Table-Aware Text Chunking Module.
Zero-dependency stdlib implementation supporting word-budget and char-budget chunking
with Markdown heading attachment, paragraph boundary preservation, and pipe-table
header repetition across oversized table splits.
"""

import re
from typing import List, Literal, NamedTuple, Optional, Union

_HEADING_RE = re.compile(r"^\s*#{1,6}\s+\S")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


class HeadingBlock(NamedTuple):
    text: str


class TableBlock(NamedTuple):
    header_line: str
    separator_line: str
    data_rows: List[str]

    def render(self) -> str:
        lines = [self.header_line, self.separator_line, *self.data_rows]
        return "\n".join(lines)


class ProseBlock(NamedTuple):
    text: str


Block = Union[HeadingBlock, TableBlock, ProseBlock]


def _is_table_separator(line: str) -> bool:
    return "|" in line and bool(_TABLE_SEP_RE.match(line))


def _is_table_start(lines: List[str], index: int) -> bool:
    return (
        index + 1 < len(lines)
        and "|" in lines[index]
        and _is_table_separator(lines[index + 1])
    )


def _parse_blocks(text: str) -> List[Block]:
    """
    Line-by-line structural parser emitting HeadingBlock, TableBlock, and ProseBlock.
    Handles headings immediately followed by a single newline and a Markdown pipe-table
    (e.g. TrafilaturaWebScraper._extract_markdown_tables() output).
    """
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    blocks: List[Block] = []
    prose_lines: List[str] = []

    def flush_prose() -> None:
        if prose_lines:
            body = "\n".join(prose_lines).strip()
            if body:
                blocks.append(ProseBlock(text=body))
            prose_lines.clear()

    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if not line.strip():
            flush_prose()
            i += 1
            continue

        if _HEADING_RE.match(line):
            flush_prose()
            blocks.append(HeadingBlock(text=line.strip()))
            i += 1
            continue

        if _is_table_start(lines, i):
            flush_prose()
            header_line = line.strip()
            separator_line = lines[i + 1].strip()
            i += 2
            data_rows: List[str] = []
            while i < n:
                row = lines[i]
                if not row.strip() or _HEADING_RE.match(row) or "|" not in row:
                    break
                data_rows.append(row.strip())
                i += 1
            blocks.append(
                TableBlock(
                    header_line=header_line,
                    separator_line=separator_line,
                    data_rows=data_rows,
                )
            )
            continue

        prose_lines.append(line)
        i += 1

    flush_prose()
    return blocks


def _measure(text: str, unit: Literal["words", "chars"]) -> int:
    if unit == "words":
        return len(text.split())
    return len(text)


def _extract_overlap(chunk_text: str, overlap: int, unit: Literal["words", "chars"]) -> str:
    if overlap <= 0 or not chunk_text:
        return ""
    if unit == "words":
        words = chunk_text.split()
        return " ".join(words[-overlap:])
    if len(chunk_text) <= overlap:
        return chunk_text.strip()
    tail = chunk_text[-overlap:]
    if not chunk_text[-overlap - 1].isspace() and not tail[0].isspace():
        sp = tail.find(" ")
        if sp != -1 and sp + 1 < len(tail):
            tail = tail[sp + 1 :]
    return tail.strip()


def _fit_overlap_prefix(
    ov: str,
    next_text: str,
    chunk_size: int,
    unit: Literal["words", "chars"],
    sep: str = "\n\n",
) -> str:
    if not ov:
        return ""
    if unit == "words":
        remaining = chunk_size - _measure(next_text, "words")
        if remaining <= 0:
            return ""
        ov_words = ov.split()
        if len(ov_words) <= remaining:
            return ov
        return " ".join(ov_words[-remaining:])
    remaining = chunk_size - len(next_text) - len(sep)
    if remaining <= 0:
        return ""
    if len(ov) <= remaining:
        return ov
    tail = ov[-remaining:]
    if not ov[-remaining - 1].isspace() and not tail[0].isspace():
        sp = tail.find(" ")
        if sp != -1 and sp + 1 < len(tail):
            tail = tail[sp + 1 :]
        else:
            return ""
    return tail.strip()


def _join_prose(left: str, right: str) -> str:
    if _HEADING_RE.match(left) and "\n" not in left:
        return f"{left}\n\n{right}"
    return f"{left} {right}"


def _split_oversized_prose(
    text: str,
    chunk_size: int,
    overlap: int,
    unit: Literal["words", "chars"],
    initial_overlap: str = "",
) -> List[str]:
    segments: List[str] = []
    for raw_line in text.split("\n"):
        stripped = raw_line.strip()
        if not stripped:
            continue
        if _HEADING_RE.match(stripped):
            segments.append(stripped)
        else:
            for sent in _SENTENCE_SPLIT_RE.split(stripped):
                s = sent.strip()
                if s:
                    segments.append(s)

    if not segments:
        return []

    sub_chunks: List[str] = []
    cur = initial_overlap
    has_real_content = False

    for seg in segments:
        if _measure(seg, unit) <= chunk_size:
            if not cur:
                cur = seg
                has_real_content = True
                continue

            if has_real_content:
                candidate = _join_prose(cur, seg)
                if _measure(candidate, unit) <= chunk_size:
                    cur = candidate
                    continue
                sub_chunks.append(cur)
                ov = _extract_overlap(cur, overlap, unit)
                trimmed_ov = _fit_overlap_prefix(ov, seg, chunk_size, unit, sep=" ")
                cur = f"{trimmed_ov} {seg}" if trimmed_ov else seg
                has_real_content = True
            else:
                candidate = f"{cur}\n\n{seg}"
                if _measure(candidate, unit) <= chunk_size:
                    cur = candidate
                else:
                    trimmed_ov = _fit_overlap_prefix(cur, seg, chunk_size, unit, sep="\n\n")
                    cur = f"{trimmed_ov}\n\n{seg}" if trimmed_ov else seg
                has_real_content = True
            continue

        # Single segment exceeds chunk_size -> flush cur and slice by word/char
        if has_real_content and cur:
            sub_chunks.append(cur)
            ov = _extract_overlap(cur, overlap, unit)
            cur = ""
            has_real_content = False
        else:
            ov = cur
            cur = ""

        if unit == "words":
            tokens = (ov.split() if ov else []) + seg.split()
            step = max(1, chunk_size - overlap)
            pos = 0
            n_tokens = len(tokens)
            while pos < n_tokens:
                end = min(pos + chunk_size, n_tokens)
                piece = " ".join(tokens[pos:end])
                if end >= n_tokens:
                    cur = piece
                    has_real_content = True
                    break
                sub_chunks.append(piece)
                pos += step
        else:
            full_seg = f"{ov}\n\n{seg}".strip() if ov else seg
            pos = 0
            n_chars = len(full_seg)
            while pos < n_chars:
                end = min(pos + chunk_size, n_chars)
                if end < n_chars:
                    space_idx = full_seg.rfind(" ", pos, end + 1)
                    if space_idx > pos + max(1, (end - pos) // 2):
                        end = space_idx
                piece = full_seg[pos:end].strip()
                if end >= n_chars:
                    if piece:
                        cur = piece
                        has_real_content = True
                    break
                if piece:
                    sub_chunks.append(piece)
                next_pos = max(pos + 1, end - overlap)
                if (
                    overlap > 0
                    and next_pos < n_chars
                    and not full_seg[next_pos].isspace()
                    and next_pos > 0
                    and not full_seg[next_pos - 1].isspace()
                ):
                    ws = full_seg.find(" ", next_pos, end)
                    if ws != -1 and ws + 1 < end:
                        next_pos = ws + 1
                pos = next_pos

    if has_real_content and cur:
        sub_chunks.append(cur)

    return sub_chunks


def _split_table_block(
    table: TableBlock,
    chunk_size: int,
    unit: Literal["words", "chars"],
    heading_prefix: str = "",
) -> List[str]:
    """
    Splits an oversized Markdown table by row, repeating header_line + separator_line
    at the top of every continuation chunk without prose overlap.
    """
    header_lines = [table.header_line, table.separator_line]
    table_chunks: List[str] = []

    if not table.data_rows:
        header_block = "\n".join(header_lines)
        if heading_prefix:
            combined = f"{heading_prefix}\n{header_block}"
            if _measure(combined, unit) <= chunk_size:
                return [combined]
            return [heading_prefix, header_block]
        return [header_block]

    current_lines: List[str] = []
    if heading_prefix:
        first_row_with_heading = "\n".join([heading_prefix, *header_lines, table.data_rows[0]])
        if _measure(first_row_with_heading, unit) <= chunk_size:
            current_lines = [heading_prefix, *header_lines]
        else:
            table_chunks.append(heading_prefix)
            current_lines = list(header_lines)
    else:
        current_lines = list(header_lines)

    has_data_row = False
    for row in table.data_rows:
        candidate = "\n".join([*current_lines, row])
        if has_data_row and _measure(candidate, unit) > chunk_size:
            table_chunks.append("\n".join(current_lines))
            current_lines = [*header_lines, row]
            has_data_row = True
        else:
            current_lines.append(row)
            has_data_row = True

    if has_data_row:
        table_chunks.append("\n".join(current_lines))

    return table_chunks


def chunk_text_structural(
    text: str,
    *,
    chunk_size: int = 400,
    overlap: int = 50,
    unit: Literal["words", "chars"] = "words",
) -> List[str]:
    """
    Splits text into structure- and table-aware chunks bounded by word or char budget.
    """
    if unit not in ("words", "chars"):
        raise ValueError(f"Unsupported chunking unit: {unit!r}. Expected 'words' or 'chars'.")

    chunk_size = max(1, int(chunk_size))
    overlap = max(0, min(int(overlap), chunk_size - 1))

    if not text or not text.strip():
        return []

    blocks = _parse_blocks(text)
    if not blocks:
        return []

    chunks: List[str] = []
    current_chunk = ""
    current_ends_with_prose = False
    pending_headings: List[str] = []

    def flush_current() -> None:
        nonlocal current_chunk, current_ends_with_prose
        if current_chunk:
            chunks.append(current_chunk)
            current_chunk = ""
            current_ends_with_prose = False

    for block in blocks:
        if isinstance(block, HeadingBlock):
            pending_headings.append(block.text)
            continue

        if isinstance(block, TableBlock):
            heading_prefix = "\n".join(pending_headings)
            pending_headings.clear()
            full_table = block.render()

            if _measure(full_table, unit) <= chunk_size:
                if heading_prefix:
                    table_with_heading = f"{heading_prefix}\n{full_table}"
                    if current_chunk and _measure(f"{current_chunk}\n\n{table_with_heading}", unit) <= chunk_size:
                        current_chunk = f"{current_chunk}\n\n{table_with_heading}"
                        current_ends_with_prose = False
                    else:
                        flush_current()
                        if _measure(table_with_heading, unit) <= chunk_size:
                            current_chunk = table_with_heading
                            current_ends_with_prose = False
                        else:
                            chunks.append(heading_prefix)
                            current_chunk = full_table
                            current_ends_with_prose = False
                else:
                    if current_chunk and _measure(f"{current_chunk}\n\n{full_table}", unit) <= chunk_size:
                        current_chunk = f"{current_chunk}\n\n{full_table}"
                        current_ends_with_prose = False
                    else:
                        flush_current()
                        current_chunk = full_table
                        current_ends_with_prose = False
            else:
                flush_current()
                chunks.extend(
                    _split_table_block(
                        block,
                        chunk_size=chunk_size,
                        unit=unit,
                        heading_prefix=heading_prefix,
                    )
                )
            continue

        # ProseBlock
        has_heading = bool(pending_headings)
        heading_prefix = "\n".join(pending_headings)
        pending_headings.clear()
        prose_text = f"{heading_prefix}\n\n{block.text}" if has_heading else block.text

        ov = ""
        if current_chunk:
            combined = f"{current_chunk}\n\n{prose_text}"
            if _measure(combined, unit) <= chunk_size:
                current_chunk = combined
                current_ends_with_prose = True
                continue
            prev_chunk = current_chunk
            prev_was_prose = current_ends_with_prose
            flush_current()
            if prev_was_prose and not has_heading and overlap > 0:
                ov = _extract_overlap(prev_chunk, overlap, unit)

        if ov:
            with_ov = f"{ov}\n\n{prose_text}"
            if _measure(with_ov, unit) <= chunk_size:
                current_chunk = with_ov
                current_ends_with_prose = True
            elif _measure(prose_text, unit) <= chunk_size:
                trimmed_ov = _fit_overlap_prefix(ov, prose_text, chunk_size, unit, sep="\n\n")
                current_chunk = f"{trimmed_ov}\n\n{prose_text}" if trimmed_ov else prose_text
                current_ends_with_prose = True
            else:
                sub_chunks = _split_oversized_prose(
                    prose_text, chunk_size, overlap, unit, initial_overlap=ov
                )
                chunks.extend(sub_chunks[:-1])
                current_chunk = sub_chunks[-1]
                current_ends_with_prose = True
        else:
            if _measure(prose_text, unit) <= chunk_size:
                current_chunk = prose_text
                current_ends_with_prose = True
            else:
                sub_chunks = _split_oversized_prose(prose_text, chunk_size, overlap, unit)
                chunks.extend(sub_chunks[:-1])
                current_chunk = sub_chunks[-1]
                current_ends_with_prose = True

    if pending_headings:
        heading_text = "\n".join(pending_headings)
        if current_chunk and _measure(f"{current_chunk}\n\n{heading_text}", unit) <= chunk_size:
            current_chunk = f"{current_chunk}\n\n{heading_text}"
        else:
            flush_current()
            current_chunk = heading_text

    flush_current()
    return chunks


def chunk_by_words(text: str, chunk_size: int = 400, overlap: int = 50) -> List[str]:
    return chunk_text_structural(text, chunk_size=chunk_size, overlap=overlap, unit="words")


def chunk_by_chars(text: str, chunk_size: int = 800, overlap: int = 150) -> List[str]:
    return chunk_text_structural(text, chunk_size=chunk_size, overlap=overlap, unit="chars")
