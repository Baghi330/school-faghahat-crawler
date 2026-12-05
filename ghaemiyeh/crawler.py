import gc
import html as html_lib
import json
import logging
import random
import re
import string
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

import httpx

from ghaemiyeh.chunk import chunk_page_content_with_html
from ghaemiyeh.config import settings
from ghaemiyeh.db import DatabaseManager
from ghaemiyeh.parse import (
    extract_show_book_metadata,
    parse_downloaded_book_html,
)
from ghaemiyeh.site import GhaemiyehSiteClient

logger = logging.getLogger(__name__)

PERSIAN_INDICATOR_WORDS = re.compile(
    r"\b(?:است|بود|شد|شده|کرده|کرد|گفت|این|آن|برای|به|از|در|که|را|یک|هم|اما|اگر|وی|یا|های|ها|نمی|می|نیست|هست|بسیار|دیگر|پیش|پس|چون|چه|همه|هیچ|روی|زیر|میان|داشت|باشد|باشند|بودند|شدند|کردند|گفتار|یکم|دوم|سوم|چهارم)\b"
)
ARABIC_INDICATOR_WORDS = re.compile(
    r"\b(?:في|على|عن|إلى|الى|من|لم|لن|أن|إن|أنما|إنما|ثم|كان|كانت|كانوا|يكون|تكون|ذلك|هذا|هذه|هؤلاء|التي|الذي|الذين|قال|روى|عنه|عليه|بين|كل)\b"
)

PERSIAN_ARABIC_TO_LATIN: Dict[str, str] = {
    "ا": "a", "آ": "a", "أ": "a", "إ": "e", "ء": "", "ب": "b", "پ": "p", "ت": "t", "ث": "s",
    "ج": "j", "چ": "ch", "ح": "h", "خ": "kh", "د": "d", "ذ": "z", "ر": "r", "ز": "z",
    "ژ": "zh", "س": "s", "ش": "sh", "ص": "s", "ض": "z", "ط": "t", "ظ": "z", "ع": "a",
    "غ": "gh", "ف": "f", "ق": "q", "ک": "k", "ك": "k", "گ": "g", "ل": "l", "م": "m",
    "ن": "n", "و": "v", "ه": "h", "ة": "h", "ی": "y", "ي": "y", "ئ": "y",
}


def generate_book_slug(title: str) -> str:
    cleaned_title = re.sub(r"^(کتاب|رساله|شرح|ترجمه|مجموعه)\s+", "", (title or "").strip())
    title_words = cleaned_title.split()
    if not title_words:
        return "book"

    first_word = title_words[0]
    if first_word.startswith("ال") and len(first_word) > 3:
        first_word = first_word[2:]

    collected_chars: List[str] = []
    for character in first_word:
        latin_char = PERSIAN_ARABIC_TO_LATIN.get(character, "")
        if latin_char:
            collected_chars.append(latin_char)

    slug = "".join(collected_chars)[:4]
    if len(slug) < 3 and len(title_words) > 1:
        second_word = title_words[1]
        if second_word.startswith("ال") and len(second_word) > 3:
            second_word = second_word[2:]
        for character in second_word:
            latin_char = PERSIAN_ARABIC_TO_LATIN.get(character, "")
            if latin_char:
                collected_chars.append(latin_char)
        slug = "".join(collected_chars)[:4]

    cleaned_slug = re.sub(r"[^a-z0-9]", "", slug.lower())
    return cleaned_slug[:4] if cleaned_slug else "book"


def generate_random_identifier(length: int = 8) -> str:
    characters = string.ascii_lowercase + string.digits
    return "".join(random.choices(characters, k=length))


def create_entity_id(book_slug: str) -> str:
    return f"{book_slug}_{generate_random_identifier(8)}"


def attach_page_ids_to_headings_tree(
    headings_tree: List[Dict[str, Any]],
    book_slug: str,
    page_id_cache: Dict[int, str],
) -> None:
    for node in headings_tree:
        page_num = node.get("page_number")
        if page_num is not None:
            if page_num not in page_id_cache:
                page_id_cache[page_num] = create_entity_id(book_slug)
            node["page_id"] = page_id_cache[page_num]
        else:
            node["page_id"] = None

        children = node.get("children") or []
        if children:
            attach_page_ids_to_headings_tree(children, book_slug, page_id_cache)


def classify_text_language(text: str, default_book_language: str = "fa") -> str:
    cleaned_text = (text or "").strip()
    if not cleaned_text:
        return default_book_language

    if re.search(r"[گچپژ]", cleaned_text) or PERSIAN_INDICATOR_WORDS.search(cleaned_text):
        return "fa"

    if ARABIC_INDICATOR_WORDS.search(cleaned_text):
        return "ar"

    if re.search(r"[\u0600-\u06ff]", cleaned_text):
        return default_book_language

    return "en"


def process_chunk_content(
    chunk_content: str,
    default_book_language: str = "fa",
) -> Tuple[str, Optional[str], str]:
    paragraphs = [paragraph.strip() for paragraph in chunk_content.split("\n\n") if paragraph.strip()]
    if not paragraphs:
        paragraphs = [chunk_content]

    fa_paragraphs: List[str] = []
    other_paragraphs: List[str] = []

    for paragraph in paragraphs:
        paragraph_lang = classify_text_language(paragraph, default_book_language)
        if paragraph_lang == "fa":
            fa_paragraphs.append(paragraph)
        else:
            other_paragraphs.append(paragraph)

    total_fa_length = sum(len(paragraph) for paragraph in fa_paragraphs)
    total_other_length = sum(len(paragraph) for paragraph in other_paragraphs)

    is_bilingual = total_fa_length >= 30 and total_other_length >= 30

    if is_bilingual:
        content_text = "\n\n".join(other_paragraphs)
        content_fa_text = "\n\n".join(fa_paragraphs)
        primary_lang = "ar"
    else:
        content_text = chunk_content
        content_fa_text = None
        if total_fa_length > total_other_length:
            primary_lang = "fa"
        elif total_other_length > 0:
            primary_lang = "ar"
        else:
            primary_lang = default_book_language

    return content_text, content_fa_text, primary_lang


def _build_page_to_heading_mapping(toc_tree: List[Dict[str, Any]]) -> Dict[int, List[str]]:
    events: List[Tuple[int, List[str]]] = []

    def walk_nodes(nodes: List[Dict[str, Any]], ancestors: List[str]) -> None:
        for node in nodes:
            current_title = str(node.get("title", "")).strip()
            current_path = ancestors + ([current_title] if current_title else [])
            page_number = int(node.get("page_number") or 0)
            if page_number > 0 and current_path:
                events.append((page_number, current_path))
            children = node.get("children") or []
            if children:
                walk_nodes(children, current_path)

    walk_nodes(toc_tree, [])
    events.sort(key=lambda item: item[0])

    mapping: Dict[int, List[str]] = {}
    for page_number, path in events:
        mapping[page_number] = path
    return mapping


def _find_heading_for_page(page_order: int, ordered_mappings: List[Tuple[int, List[str]]]) -> List[str]:
    active_path: List[str] = []
    for start_page_order, path in ordered_mappings:
        if start_page_order <= page_order:
            active_path = path
        else:
            break
    return active_path


def _count_toc_nodes(toc_tree: List[Dict[str, Any]]) -> int:
    total = 0
    for node in toc_tree:
        total += 1
        total += _count_toc_nodes(node.get("children") or [])
    return total


class GhaemiyehBookCrawler:
    def __init__(self, database: DatabaseManager, site_client: GhaemiyehSiteClient) -> None:
        self.database = database
        self.site_client = site_client

    @staticmethod
    def write_atomic_json(target_path: Path, data: Any) -> None:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = target_path.with_suffix(target_path.suffix + ".tmp")
        with open(temp_path, "w", encoding="utf-8") as file_handle:
            json.dump(data, file_handle, ensure_ascii=False, indent=2)
        temp_path.replace(target_path)

    @staticmethod
    def append_jsonl_records(target_path: Path, records: List[Dict[str, Any]]) -> None:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        with open(target_path, "a", encoding="utf-8") as file_handle:
            for record in records:
                file_handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    async def _fetch_book_from_reader_api(
        self,
        source_book_id: str,
        title: str,
        api_info: Dict[str, Any],
    ) -> Dict[str, Any]:
        sections = api_info.get("sections") or []
        raw_toc = api_info.get("toc_json") or []

        section_page_to_order: Dict[Tuple[int, int], int] = {}
        pages: List[Dict[str, Any]] = []
        html_pages_parts: List[str] = []
        global_page_order = 0

        for section in sections:
            section_id = int(section.get("id") or 1)
            total_pages = int(section.get("totalPages") or 0)
            for page_num in range(1, total_pages + 1):
                global_page_order += 1
                section_page_to_order[(section_id, page_num)] = global_page_order

                try:
                    page_data = await self.site_client.fetch_reader_page(source_book_id, section_id, page_num)
                except Exception as error:
                    logger.warning(
                        "Failed fetching reader page %s (section=%s) of book %s: %s",
                        page_num,
                        section_id,
                        source_book_id,
                        error,
                    )
                    continue

                if not page_data:
                    continue

                raw_text = str(page_data.get("text") or "").strip()
                paragraphs = [" ".join(line.split()) for line in raw_text.splitlines() if line.strip()]
                paragraph_htmls = [f"<p>{html_lib.escape(p)}</p>" for p in paragraphs]
                source_page_id = int(page_data.get("pageId") or global_page_order)

                pages.append(
                    {
                        "element_id": f"s{section_id}-pg{source_page_id}",
                        "section_id": section_id,
                        "source_page_id": source_page_id,
                        "page_order": global_page_order,
                        "paragraphs": paragraphs,
                        "paragraph_htmls": paragraph_htmls,
                        "footnotes": [],
                    }
                )
                page_inner_html = "\n".join(paragraph_htmls)
                html_pages_parts.append(f'<div class="page" id="s{section_id}-pg{source_page_id}">\n{page_inner_html}\n</div>')

        section_counter = 0

        def convert_toc_nodes(nodes: List[Dict[str, Any]], level: int) -> List[Dict[str, Any]]:
            nonlocal section_counter
            converted: List[Dict[str, Any]] = []
            for node in nodes:
                node_title = str(node.get("title") or "").strip()
                if not node_title:
                    continue
                section_counter += 1
                target_sec = int(node.get("sectionId") or 0)
                target_pg = int(node.get("targetPageNumber") or 0)
                mapped_order = section_page_to_order.get((target_sec, target_pg), target_pg if target_pg > 0 else None)
                children = convert_toc_nodes(node.get("children") or [], level + 1)
                converted.append(
                    {
                        "page_number": mapped_order,
                        "level": level,
                        "title": node_title,
                        "section_order": section_counter,
                        "children": children,
                        "page_id": None,
                    }
                )
            return converted

        toc_tree = convert_toc_nodes(raw_toc, 1)
        full_html = (
            "<!doctype html>\n<html dir=\"rtl\" lang=\"fa\">\n<head><meta charset=\"utf-8\"/>"
            f"<title>{html_lib.escape(title)}</title></head>\n<body>\n"
            + "\n".join(html_pages_parts)
            + "\n</body>\n</html>"
        )
        return {"toc": toc_tree, "pages": pages, "html": full_html}

    async def _download_cover_image(self, cover_url: Optional[str], book_directory: Path) -> None:
        if not cover_url:
            return
        try:
            image_bytes = await self.site_client.fetch_binary(cover_url)
            if not image_bytes:
                return
            parsed_path = Path(urlparse(cover_url).path)
            extension = parsed_path.suffix.lower() if parsed_path.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp") else ".jpg"
            cover_path = book_directory / f"cover{extension}"
            temp_cover_path = cover_path.with_suffix(extension + ".tmp")
            temp_cover_path.write_bytes(image_bytes)
            temp_cover_path.replace(cover_path)
        except Exception as error:
            logger.warning("Could not download cover image %s: %s", cover_url, error)

    async def crawl_book(
        self,
        source_book_id: str,
        assigned_book_id: Optional[str] = None,
        book_category: str = "",
        should_resume: bool = False,
    ) -> Dict[str, Any]:
        source_book_id = str(source_book_id).strip()
        show_book_url = urljoin(settings.BASE_URL, f"/show-book/{source_book_id}")
        show_book_html = await self.site_client.fetch_show_book_html(source_book_id)
        metadata = extract_show_book_metadata(show_book_html, settings.BASE_URL, show_book_url)

        title = metadata.get("title") or f"کتاب {source_book_id}"
        author = metadata.get("author") or ""
        resolved_category = book_category or metadata.get("category") or "عمومی"
        html_download_url = metadata.get("html_download_url")

        api_info = await self.site_client.fetch_book_info_api(source_book_id)
        default_language = "fa"
        if api_info:
            if not author and api_info.get("author"):
                author = str(api_info["author"]).strip()
            if api_info.get("book_name"):
                title = str(api_info["book_name"]).strip() or title
            if api_info.get("language"):
                default_language = str(api_info["language"]).strip() or "fa"

        if not html_download_url and not (api_info and api_info.get("sections")):
            raise RuntimeError(f"Neither HTML download link nor reader API sections found for book {source_book_id}")

        book_id = self.database.register_book(
            source_id=source_book_id,
            title=title,
            author=author,
            url=show_book_url,
            category=resolved_category,
            assigned_book_id=assigned_book_id,
        )
        new_document_prefix = generate_book_slug(title or f"book_{source_book_id}")
        book_slug = self.database.get_or_set_document_prefix(source_book_id, new_document_prefix)

        book_directory = Path(settings.OUTPUT_DIR) / "books" / str(book_id)
        book_directory.mkdir(parents=True, exist_ok=True)

        cover_url = (api_info.get("cover") if api_info else None) or metadata.get("cover_url")
        if cover_url:
            cover_url = urljoin(settings.BASE_URL, str(cover_url).strip())
        await self._download_cover_image(cover_url, book_directory)

        downloaded_html: Optional[str] = None
        if html_download_url:
            try:
                downloaded_html = await self.site_client.fetch_html(html_download_url)
            except httpx.HTTPStatusError as status_error:
                if status_error.response.status_code == 404 and api_info and api_info.get("sections"):
                    logger.warning(
                        "Download HTML returned 404 for book %s; falling back to ebook-reader API...",
                        source_book_id,
                    )
                else:
                    raise

        if downloaded_html:
            html_file_path = book_directory / "book.html"
            temp_html_path = html_file_path.with_suffix(".html.tmp")
            temp_html_path.write_text(downloaded_html, encoding="utf-8")
            temp_html_path.replace(html_file_path)

            parsed_book = parse_downloaded_book_html(downloaded_html)
            del downloaded_html
            if not title and parsed_book.get("title"):
                title = parsed_book["title"]
            toc_tree = parsed_book.get("toc", [])
            pages = parsed_book.get("pages", [])
            del parsed_book
        else:
            parsed_book = await self._fetch_book_from_reader_api(source_book_id, title, api_info or {})
            toc_tree = parsed_book["toc"]
            pages = parsed_book["pages"]
            generated_html = parsed_book["html"]
            html_file_path = book_directory / "book.html"
            temp_html_path = html_file_path.with_suffix(".html.tmp")
            temp_html_path.write_text(generated_html, encoding="utf-8")
            temp_html_path.replace(html_file_path)
            del generated_html
            del parsed_book
        headings_count = _count_toc_nodes(toc_tree)

        page_id_cache: Dict[int, str] = {}
        if toc_tree:
            attach_page_ids_to_headings_tree(toc_tree, book_slug, page_id_cache)

        page_heading_map = _build_page_to_heading_mapping(toc_tree)
        ordered_heading_mappings = sorted(page_heading_map.items(), key=lambda item: item[0])

        export_volume_number = 0
        volume_output_file = book_directory / f"volume_{export_volume_number:03d}.jsonl"
        completed_pages = self.database.get_completed_pages(source_book_id, export_volume_number) if should_resume else set()

        if not should_resume and volume_output_file.exists():
            volume_output_file.unlink()

        total_pages_saved = 0
        total_chunks_saved = 0
        encountered_errors: List[Dict[str, str]] = []

        for page_entry in pages:
            page_order = int(page_entry["page_order"])
            if should_resume and page_order in completed_pages:
                continue

            paragraphs = page_entry.get("paragraphs") or []
            paragraph_htmls = page_entry.get("paragraph_htmls") or []
            footnotes = page_entry.get("footnotes") or []
            if not paragraphs:
                self.database.mark_page_status(
                    source_book_id,
                    export_volume_number,
                    page_order,
                    page_order,
                    "empty",
                    0,
                )
                continue

            try:
                chunks = chunk_page_content_with_html(paragraphs, paragraph_htmls)
                if not chunks:
                    self.database.mark_page_status(
                        source_book_id,
                        export_volume_number,
                        page_order,
                        page_order,
                        "empty",
                        0,
                    )
                    continue

                headings_path = _find_heading_for_page(page_order, ordered_heading_mappings)
                section_title = headings_path[0] if headings_path else None
                bab_title = headings_path[1] if len(headings_path) > 1 else None
                page_heading = headings_path[-1] if headings_path else None

                if page_order not in page_id_cache:
                    page_id_cache[page_order] = create_entity_id(book_slug)
                page_identifier = page_id_cache[page_order]

                chunk_records: List[Dict[str, Any]] = []
                for sub_order, (raw_chunk, chunk_html) in enumerate(chunks, start=1):
                    content_text, content_fa_text, detected_lang = process_chunk_content(
                        raw_chunk,
                        default_book_language=default_language,
                    )
                    chunk_document_id = page_identifier if sub_order == 1 else create_entity_id(book_slug)
                    record = {
                        "id": chunk_document_id,
                        "main_type": resolved_category,
                        "sub_type": "book_page",
                        "book_id": str(book_id),
                        "content": content_text,
                        "content_fa": content_fa_text,
                        "content_xml": chunk_html,
                        "author": author or None,
                        "meta_info": {
                            "ref_books": None,
                            "sanad_xml": None,
                            "narrator": None,
                            "surah_index": None,
                            "ayah_number": None,
                            "surah": None,
                            "surah_name": None,
                            "section_type": "book_page",
                            "title": page_heading or None,
                            "tag_or_narrator": None,
                            "date": None,
                            "source_url": show_book_url,
                            "source": "ghaemiyeh",
                            "keywords": None,
                        },
                        "book_title": title,
                        "volume": str(export_volume_number),
                        "section": section_title,
                        "page": str(page_order),
                        "volume_number": export_volume_number,
                        "section_number": None,
                        "page_number": page_order,
                        "child_order": int(page_order * 10000 + sub_order),
                        "bab": bab_title,
                        "ref_cursor": None,
                        "ref_key": None,
                        "ref_url": None,
                        "headings": headings_path if headings_path else None,
                        "sub_order": sub_order,
                        "page_order": page_order,
                        "page_chunk_count": len(chunks),
                        "page_id": page_identifier,
                        "child_id": None,
                        "child_path": None,
                        "parent_section_id": None,
                        "interpretations": [],
                        "ai_subject": None,
                        "ai_translate": None,
                        "ai_propositions": None,
                        "ai_persons": None,
                        "ai_main_message": None,
                        "ai_keywords": None,
                        "ai_central_concepts": None,
                        "footnotes": [
                            {
                                "text": footnote_text,
                                "main_type": "source_footnote",
                                "order": footnote_index,
                                "refrence_ids": None,
                            }
                            for footnote_index, footnote_text in enumerate(footnotes, 1)
                        ],
                        "lang": detected_lang,
                        "embedding": None,
                    }
                    chunk_records.append(record)

                self.append_jsonl_records(volume_output_file, chunk_records)
                self.database.mark_page_status(
                    source_book_id,
                    export_volume_number,
                    page_order,
                    page_order,
                    "completed",
                    len(chunk_records),
                )
                total_pages_saved += 1
                total_chunks_saved += len(chunk_records)

            except Exception as error:
                logger.exception("Failed processing page %s of book %s", page_order, source_book_id)
                encountered_errors.append({"page": str(page_order), "error": str(error)})
                self.database.mark_page_status(
                    source_book_id,
                    export_volume_number,
                    page_order,
                    page_order,
                    "error",
                    0,
                    str(error),
                )

        completed_pages_final = self.database.get_completed_pages(source_book_id, export_volume_number)
        actual_pages_count = len(completed_pages_final) if completed_pages_final else total_pages_saved

        volume_book_data = {
            "id": f"{book_id}_v{export_volume_number}",
            "main_type": resolved_category,
            "book_id": int(book_id) if str(book_id).isdigit() else book_id,
            "author": author or None,
            "meta_info": {
                "ref_books": None,
                "keywords": [],
            },
            "book_title": title,
            "volume_number": export_volume_number,
            "section_count": headings_count,
            "page_count": actual_pages_count,
            "child_order": 1,
            "ref_key": "ghaemiyeh",
            "ref_url": show_book_url,
            "headings": toc_tree,
        }

        self.write_atomic_json(book_directory / "book.json", volume_book_data)
        self.write_atomic_json(book_directory / "book_v0.json", volume_book_data)

        del pages
        del toc_tree
        del page_id_cache
        gc.collect()

        logger.info(
            "Finished book_id=%s (source=%s): pages=%s chunks=%s",
            book_id,
            source_book_id,
            total_pages_saved,
            total_chunks_saved,
        )

        return {
            "book_id": str(book_id),
            "document_prefix": book_slug,
            "source_book_id": source_book_id,
            "headings_count": headings_count,
            "pages_saved_this_run": total_pages_saved,
            "chunks_saved_this_run": total_chunks_saved,
            "output": str(book_directory),
            "errors": len(encountered_errors),
        }
