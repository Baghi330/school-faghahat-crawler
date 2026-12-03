import json
import logging
import random
import re
import string
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin

from ghaemiyeh.chunk import chunk_page_content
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


def _convert_headings_tree(
    toc_tree: List[Dict[str, Any]],
    book_slug: str,
    page_id_cache: Dict[int, str],
) -> List[Dict[str, Any]]:
    section_order = 0

    def convert_nodes(nodes: List[Dict[str, Any]], level: int) -> List[Dict[str, Any]]:
        nonlocal section_order
        converted_nodes: List[Dict[str, Any]] = []
        for node in nodes:
            section_order += 1
            raw_page_order = int(node.get("page_order") or 0)
            page_number = raw_page_order if raw_page_order > 0 else None
            page_id = None
            if page_number is not None:
                if page_number not in page_id_cache:
                    page_id_cache[page_number] = create_entity_id(book_slug)
                page_id = page_id_cache[page_number]

            converted_nodes.append(
                {
                    "page_number": page_number,
                    "level": level,
                    "title": str(node.get("title", "")).strip(),
                    "section_order": section_order,
                    "children": convert_nodes(node.get("children") or [], level + 1),
                    "page_id": page_id,
                }
            )
        return converted_nodes

    return convert_nodes(toc_tree, 1)


def _build_page_to_heading_mapping(headings_tree: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    flattened_entries: List[Dict[str, Any]] = []

    def walk_nodes(
        nodes: List[Dict[str, Any]],
        ancestors: List[str],
        parent_section_id: Optional[str],
        inherited_bab: Optional[str],
    ) -> None:
        for node in nodes:
            node_title = node["title"]
            page_number = node.get("page_number")
            section_order = node.get("section_order", 1)
            current_path = ancestors + [node_title]

            current_bab = inherited_bab
            if any(keyword in node_title for keyword in ["باب", "درس"]):
                current_bab = node_title

            if page_number is not None:
                flattened_entries.append(
                    {
                        "child_id": f"child_{section_order}",
                        "section": node_title,
                        "parent_section_id": parent_section_id or f"sec_{section_order}",
                        "child_path": " / ".join(current_path),
                        "headings": list(current_path),
                        "page_number": page_number,
                        "bab": current_bab,
                    }
                )

            walk_nodes(
                node.get("children", []),
                current_path,
                f"sec_{section_order}",
                current_bab,
            )

    walk_nodes(headings_tree, [], None, None)
    flattened_entries.sort(key=lambda item: item["page_number"])
    return flattened_entries


def _find_heading_for_page(
    page_order: int,
    sorted_page_mappings: List[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    if not sorted_page_mappings:
        return None

    matched_entry: Optional[Dict[str, Any]] = None
    for candidate in sorted_page_mappings:
        if candidate["page_number"] <= page_order:
            matched_entry = candidate
        else:
            break

    return matched_entry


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

        if not html_download_url:
            raise RuntimeError(f"HTML download link not found for book {source_book_id}")

        book_id = self.database.register_book(
            source_id=source_book_id,
            title=title,
            author=author,
            url=show_book_url,
            category=resolved_category,
            assigned_book_id=assigned_book_id,
        )
        document_prefix = self.database.get_or_set_document_prefix(
            source_book_id,
            generate_book_slug(title or f"book_{source_book_id}"),
        )

        book_directory = Path(settings.OUTPUT_DIR) / "books" / str(book_id)
        book_directory.mkdir(parents=True, exist_ok=True)

        downloaded_html = await self.site_client.fetch_html(html_download_url)
        parsed_book = parse_downloaded_book_html(downloaded_html)
        if not title and parsed_book.get("title"):
            title = parsed_book["title"]

        page_id_cache: Dict[int, str] = {}
        toc_tree = _convert_headings_tree(
            parsed_book.get("toc", []),
            document_prefix,
            page_id_cache,
        )
        pages = parsed_book.get("pages", [])
        headings_count = _count_toc_nodes(toc_tree)

        ordered_heading_mappings = _build_page_to_heading_mapping(toc_tree)

        export_volume_number = 0
        volume_output_file = book_directory / f"volume_{export_volume_number:03d}.jsonl"
        completed_pages = self.database.get_completed_pages(source_book_id, export_volume_number) if should_resume else set()

        legacy_volume_output_file = book_directory / "volume_001.jsonl"
        if not should_resume and volume_output_file.exists():
            volume_output_file.unlink()
        if legacy_volume_output_file.exists():
            legacy_volume_output_file.unlink()

        total_pages_saved = 0
        total_chunks_saved = 0
        encountered_errors: List[Dict[str, str]] = []

        for page_entry in pages:
            page_order = int(page_entry["page_order"])
            if should_resume and page_order in completed_pages:
                continue

            paragraphs = page_entry.get("paragraphs") or []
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
                chunks = chunk_page_content(paragraphs)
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

                matching_heading_entry = _find_heading_for_page(page_order, ordered_heading_mappings)
                section_title = matching_heading_entry["section"] if matching_heading_entry else None
                parent_section_id = matching_heading_entry["parent_section_id"] if matching_heading_entry else None
                child_id = matching_heading_entry["child_id"] if matching_heading_entry else None
                child_path = matching_heading_entry["child_path"] if matching_heading_entry else None
                headings_list = matching_heading_entry["headings"] if matching_heading_entry else None
                bab_title = matching_heading_entry.get("bab") if matching_heading_entry else None
                page_heading = headings_list[-1] if headings_list else None

                if page_order not in page_id_cache:
                    page_id_cache[page_order] = create_entity_id(document_prefix)
                page_identifier = page_id_cache[page_order]
                chunk_records: List[Dict[str, Any]] = []

                for sub_order, raw_chunk in enumerate(chunks, start=1):
                    content_text, content_fa_text, detected_lang = process_chunk_content(
                        raw_chunk,
                        default_book_language=default_language,
                    )
                    chunk_id = page_identifier if sub_order == 1 else create_entity_id(document_prefix)
                    record = {
                        "id": chunk_id,
                        "main_type": resolved_category,
                        "sub_type": "book_page",
                        "book_id": int(book_id) if str(book_id).isdigit() else book_id,
                        "content": content_text,
                        "content_fa": content_fa_text,
                        "content_xml": None,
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
                        "headings": headings_list,
                        "sub_order": sub_order,
                        "page_order": page_order,
                        "page_chunk_count": len(chunks),
                        "page_id": page_identifier,
                        "child_id": child_id,
                        "child_path": child_path,
                        "parent_section_id": parent_section_id,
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
                encountered_errors.append({"url": show_book_url, "error": str(error)})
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
            "total_volumes": 1,
            "section_count": headings_count,
            "page_count": actual_pages_count,
            "child_order": 1,
            "ref_key": "ghaemiyeh",
            "ref_url": show_book_url,
            "headings": toc_tree,
        }

        self.write_atomic_json(book_directory / "book.json", volume_book_data)
        self.write_atomic_json(book_directory / "book_v0.json", volume_book_data)

        manifest_data = {
            "book_id": int(book_id) if str(book_id).isdigit() else book_id,
            "book_title": title,
            "author": author or None,
            "main_type": resolved_category,
            "total_volumes": 1,
            "crawl_updated_at": datetime.now(timezone.utc).isoformat(),
            "last_run_pages_saved": total_pages_saved,
            "last_run_chunks_saved": total_chunks_saved,
            "errors": encountered_errors,
            "files": sorted(file_path.name for file_path in book_directory.glob("*.json*") if file_path.name != "manifest.json"),
        }
        self.write_atomic_json(book_directory / "manifest.json", manifest_data)

        logger.info(
            "Finished book_id=%s (source=%s): pages=%s chunks=%s",
            book_id,
            source_book_id,
            total_pages_saved,
            total_chunks_saved,
        )

        return {
            "book_id": str(book_id),
            "document_prefix": document_prefix,
            "source_book_id": source_book_id,
            "is_single_volume": True,
            "headings_count": headings_count,
            "pages_saved_this_run": total_pages_saved,
            "chunks_saved_this_run": total_chunks_saved,
            "output": str(book_directory),
            "errors": len(encountered_errors),
        }
