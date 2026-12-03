from typing import List, Optional, Tuple

from ghaemiyeh.config import settings

try:
    import tiktoken

    TOKEN_ENCODER = tiktoken.get_encoding("cl100k_base")
except Exception:
    TOKEN_ENCODER = None


def count_tokens(text: str) -> int:
    if not text:
        return 0
    if TOKEN_ENCODER is not None:
        return len(TOKEN_ENCODER.encode(text))
    return max(1, len(text.split()))


def split_text_by_token_limit(text: str, token_limit: int) -> List[str]:
    if not text:
        return []

    if TOKEN_ENCODER is not None:
        token_ids = TOKEN_ENCODER.encode(text)
        chunks: List[str] = []
        for index in range(0, len(token_ids), token_limit):
            token_slice = token_ids[index : index + token_limit]
            decoded_text = TOKEN_ENCODER.decode(token_slice, errors="replace")
            if decoded_text.strip():
                chunks.append(decoded_text.strip())
        return chunks

    words = text.split()
    chunks = []
    for index in range(0, len(words), token_limit):
        word_slice = words[index : index + token_limit]
        chunks.append(" ".join(word_slice))
    return chunks


def chunk_page_content_with_html(
    paragraphs: List[str],
    paragraph_htmls: Optional[List[str]] = None,
) -> List[Tuple[str, str]]:
    if not paragraph_htmls or len(paragraph_htmls) != len(paragraphs):
        paragraph_htmls = [f"<p>{paragraph}</p>" for paragraph in paragraphs]

    normalized_units: List[Tuple[str, str]] = []
    for paragraph, paragraph_html in zip(paragraphs, paragraph_htmls):
        if count_tokens(paragraph) > settings.CHUNK_MAX_TOKENS:
            for split_part in split_text_by_token_limit(paragraph, settings.CHUNK_MAX_TOKENS):
                normalized_units.append((split_part, paragraph_html))
        else:
            normalized_units.append((paragraph, paragraph_html))

    result_chunks: List[Tuple[str, str]] = []
    current_chunk_units: List[Tuple[str, str]] = []
    current_chunk_size = 0

    for unit_text, unit_html in normalized_units:
        unit_token_count = count_tokens(unit_text)

        if current_chunk_units and (current_chunk_size + unit_token_count > settings.CHUNK_TARGET_TOKENS):
            result_chunks.append(
                (
                    "\n\n".join(text for text, _ in current_chunk_units),
                    "\n".join(html_part for _, html_part in current_chunk_units),
                )
            )

            carry_over_units: List[Tuple[str, str]] = []
            carry_over_size = 0
            for prev_text, prev_html in reversed(current_chunk_units):
                previous_size = count_tokens(prev_text)
                if carry_over_size + previous_size > settings.CHUNK_OVERLAP_TOKENS:
                    break
                carry_over_units.insert(0, (prev_text, prev_html))
                carry_over_size += previous_size

            current_chunk_units = carry_over_units
            current_chunk_size = carry_over_size

        current_chunk_units.append((unit_text, unit_html))
        current_chunk_size += unit_token_count

        if current_chunk_size >= settings.CHUNK_MAX_TOKENS:
            result_chunks.append(
                (
                    "\n\n".join(text for text, _ in current_chunk_units),
                    "\n".join(html_part for _, html_part in current_chunk_units),
                )
            )
            current_chunk_units = []
            current_chunk_size = 0

    if current_chunk_units:
        result_chunks.append(
            (
                "\n\n".join(text for text, _ in current_chunk_units),
                "\n".join(html_part for _, html_part in current_chunk_units),
            )
        )

    return [(text, html_part) for text, html_part in result_chunks if text.strip()]


def chunk_page_content(paragraphs: List[str]) -> List[str]:
    return [text for text, _ in chunk_page_content_with_html(paragraphs)]
