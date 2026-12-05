import html as html_lib
import json
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag


def clean_text(raw_text: Optional[str]) -> str:
    if not raw_text:
        return ""
    return " ".join(raw_text.split())


def extract_csrf_token(page_html: str) -> str:
    match = re.search(r'<meta\s+name=["\']csrf-token["\']\s+content=["\']([^"\']+)["\']', page_html)
    if match:
        return match.group(1)
    return ""


def extract_livewire_snapshot(page_html: str, component_suffix: str) -> Optional[str]:
    for raw_snapshot in re.findall(r'wire:snapshot="([^"]+)"', page_html):
        decoded_snapshot = html_lib.unescape(raw_snapshot)
        try:
            parsed_snapshot = json.loads(decoded_snapshot)
        except Exception:
            continue
        component_name = str(parsed_snapshot.get("memo", {}).get("name", ""))
        if component_name.endswith(component_suffix):
            return decoded_snapshot
    return None


def extract_categories_from_html(page_html: str) -> List[Dict[str, str]]:
    soup = BeautifulSoup(page_html, "lxml")
    categories: List[Dict[str, str]] = []
    seen_ids = set()

    for element in soup.find_all(attrs={"wire:click": True}):
        wire_action = str(element.get("wire:click", ""))
        match = re.search(r"changeCategory\((\d+)\)", wire_action)
        if not match:
            continue
        category_id = match.group(1)
        if category_id in seen_ids:
            continue
        seen_ids.add(category_id)
        category_name = clean_text(element.get_text(" ", strip=True))
        categories.append({"id": category_id, "name": category_name})

    for anchor in soup.select('a[href*="category[id]="]'):
        href = str(anchor.get("href", ""))
        match = re.search(r"category\[id\]=(\d+)", href)
        if not match:
            continue
        category_id = match.group(1)
        if category_id in seen_ids:
            continue
        seen_ids.add(category_id)
        category_name = clean_text(anchor.get_text(" ", strip=True))
        categories.append({"id": category_id, "name": category_name})

    return categories


def extract_books_from_category_snapshot(snapshot_json: str, base_url: str) -> Tuple[List[Dict[str, Any]], bool]:
    parsed_snapshot = json.loads(snapshot_json)
    data = parsed_snapshot.get("data", {})
    has_more = bool(data.get("hasMore", False))

    raw_books_wrapper = data.get("books", [])
    raw_books_list: List[Any] = []
    if isinstance(raw_books_wrapper, list) and raw_books_wrapper:
        first_item = raw_books_wrapper[0]
        if isinstance(first_item, list):
            raw_books_list = first_item

    extracted_books: List[Dict[str, Any]] = []
    for entry in raw_books_list:
        book_payload = entry[0] if isinstance(entry, list) and entry else entry
        if not isinstance(book_payload, dict):
            continue
        source_id = str(book_payload.get("id", "")).strip()
        if not source_id:
            continue
        extracted_books.append(
            {
                "source_id": source_id,
                "title": clean_text(str(book_payload.get("title", ""))),
                "author": clean_text(str(book_payload.get("writer", ""))),
                "url": urljoin(base_url, f"/show-book/{source_id}"),
            }
        )

    return extracted_books, has_more


LANGUAGE_ROOT_CATEGORY_IDS = {
    "48948", "48949", "48951", "48953", "48955", "48957",
    "48959", "48961", "48963", "48965", "48967", "57094", "57096", "57098",
}


def strip_category_number_prefix(category_name: str) -> str:
    cleaned = clean_text(category_name)
    return re.sub(r"^\d+\s*[-–]\s*", "", cleaned).strip() or cleaned


def extract_show_book_metadata(show_book_html: str, base_url: str, source_url: str = "") -> Dict[str, Any]:
    soup = BeautifulSoup(show_book_html, "lxml")

    book_title = ""
    h1_element = soup.find("h1")
    if h1_element:
        book_title = clean_text(h1_element.get_text(" ", strip=True))
    if not book_title and soup.title and soup.title.string:
        book_title = clean_text(soup.title.string)

    author_name = ""
    category_items: List[Tuple[str, str]] = []
    seen_category_ids = set()
    for anchor in soup.select('a[href*="category[id]="]'):
        href = str(anchor.get("href", ""))
        match = re.search(r"category\[id\]=(\d+)", href)
        cat_id = match.group(1) if match else ""
        text = clean_text(anchor.get_text(" ", strip=True))
        if text and cat_id not in seen_category_ids:
            seen_category_ids.add(cat_id)
            category_items.append((cat_id, text))

    main_category = ""
    for cat_id, cat_text in category_items:
        if cat_id in LANGUAGE_ROOT_CATEGORY_IDS:
            continue
        main_category = strip_category_number_prefix(cat_text)
        break
    if not main_category and category_items:
        main_category = strip_category_number_prefix(category_items[0][1])

    html_download_url: Optional[str] = None
    for anchor in soup.select('a[href*="/library/download/"]'):
        href = str(anchor.get("href", "")).strip()
        anchor_text = clean_text(anchor.get_text(" ", strip=True)).lower()
        if "html" in anchor_text:
            html_download_url = urljoin(base_url, href)
            break

    cover_url: Optional[str] = None
    cover_img = soup.select_one('img[src*="book-cover"]')
    if cover_img and cover_img.get("src"):
        cover_url = urljoin(base_url, str(cover_img["src"]).strip())

    snapshot_str = extract_livewire_snapshot(show_book_html, "components.show-book")
    other_volume_ids: List[str] = []
    if snapshot_str:
        try:
            snapshot_data = json.loads(snapshot_str).get("data", {})
            raw_other = snapshot_data.get("otherJelds", [])
            if isinstance(raw_other, list) and raw_other and isinstance(raw_other[0], list):
                for jeld_entry in raw_other[0]:
                    jeld_dict = jeld_entry[0] if isinstance(jeld_entry, list) and jeld_entry else jeld_entry
                    if isinstance(jeld_dict, dict) and jeld_dict.get("id"):
                        other_volume_ids.append(str(jeld_dict["id"]))
        except Exception:
            pass

    if not author_name:
        meta_text = clean_text(soup.get_text(" ", strip=True))
        author_match = re.search(r"(?:نویسنده|مؤلف|پدیدآور)\s*[:：]\s*([^|\n\r]{2,80})", meta_text)
        if author_match:
            author_name = clean_text(author_match.group(1))

    return {
        "title": book_title,
        "author": author_name,
        "category": main_category,
        "html_download_url": html_download_url,
        "cover_url": cover_url,
        "other_volume_ids": other_volume_ids,
        "source_url": source_url,
    }


def _parse_page_element_id(element_id: str, fallback_order: int) -> Tuple[int, int]:
    match = re.match(r"s(\d+)-pg(\d+)", element_id or "")
    if match:
        return int(match.group(1)), int(match.group(2))
    return 1, fallback_order


def _extract_toc_tree(soup: BeautifulSoup, page_id_to_order: Dict[str, int]) -> List[Dict[str, Any]]:
    toc_nav = soup.select_one("nav.toc")
    if not toc_nav:
        return []

    root_nodes: List[Dict[str, Any]] = []
    level_stack: List[Tuple[int, Dict[str, Any]]] = []
    section_counter = 0

    for list_item in toc_nav.select("li"):
        anchor = list_item.find("a", href=True)
        if not anchor:
            continue
        title = clean_text(anchor.get_text(" ", strip=True))
        if not title:
            continue

        href = str(anchor.get("href", "")).strip()
        target_id = href[1:] if href.startswith("#") else href
        page_order = page_id_to_order.get(target_id, 0)

        raw_level = 0
        for class_name in list_item.get("class", []):
            level_match = re.match(r"lvl(\d+)", str(class_name))
            if level_match:
                raw_level = int(level_match.group(1))
                break

        section_counter += 1
        node: Dict[str, Any] = {
            "page_number": page_order if page_order > 0 else None,
            "level": raw_level + 1,
            "title": title,
            "section_order": section_counter,
            "children": [],
            "page_id": None,
        }

        while level_stack and level_stack[-1][0] >= raw_level:
            level_stack.pop()

        if level_stack:
            level_stack[-1][1]["children"].append(node)
        else:
            root_nodes.append(node)

        level_stack.append((raw_level, node))

    return root_nodes


def _extract_single_page(page_div: Tag, page_order: int) -> Dict[str, Any]:
    element_id = str(page_div.get("id", "")).strip()
    section_id, source_page_id = _parse_page_element_id(element_id, page_order)

    footnotes: List[str] = []
    for footnote_container in page_div.select(".footnotes"):
        for footnote_item in footnote_container.select(".footnote"):
            footnote_text = clean_text(footnote_item.get_text(" ", strip=True))
            if footnote_text:
                footnotes.append(footnote_text)
        footnote_container.decompose()

    if not footnotes:
        for standalone_footnote in page_div.select(".footnote"):
            footnote_text = clean_text(standalone_footnote.get_text(" ", strip=True))
            if footnote_text:
                footnotes.append(footnote_text)
            standalone_footnote.decompose()

    paragraphs: List[str] = []
    paragraph_htmls: List[str] = []
    for block in page_div.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "blockquote"]):
        block_text = clean_text(block.get_text(" ", strip=True))
        if block_text and (not paragraphs or paragraphs[-1] != block_text):
            paragraphs.append(block_text)
            paragraph_htmls.append(str(block))

    if not paragraphs:
        fallback_text = clean_text(page_div.get_text(" ", strip=True))
        if fallback_text:
            paragraphs = [fallback_text]
            paragraph_htmls = [str(page_div)]

    return {
        "element_id": element_id,
        "section_id": section_id,
        "source_page_id": source_page_id,
        "page_order": page_order,
        "paragraphs": paragraphs,
        "paragraph_htmls": paragraph_htmls,
        "footnotes": footnotes,
    }


def _strip_heavy_assets_for_parsing(raw_html: str) -> str:
    stripped = re.sub(r"<style\b[^>]*>.*?</style>", "", raw_html, flags=re.DOTALL | re.IGNORECASE)
    return re.sub(r"data:image/[^;\"'\s>]+;base64,[A-Za-z0-9+/=]+", "", stripped)


def parse_downloaded_book_html(book_html: str) -> Dict[str, Any]:
    lightweight_html = _strip_heavy_assets_for_parsing(book_html)
    soup = BeautifulSoup(lightweight_html, "lxml")
    try:
        title = ""
        title_h1 = soup.select_one("header.title-page h1")
        if title_h1:
            title = clean_text(title_h1.get_text(" ", strip=True))
        elif soup.title and soup.title.string:
            title = clean_text(soup.title.string)

        page_elements = soup.select("div.page")
        page_id_to_order: Dict[str, int] = {}
        for index, page_div in enumerate(page_elements, start=1):
            element_id = str(page_div.get("id", "")).strip()
            if element_id:
                page_id_to_order[element_id] = index

        toc_tree = _extract_toc_tree(soup, page_id_to_order)

        parsed_pages: List[Dict[str, Any]] = []
        for index, page_div in enumerate(page_elements, start=1):
            parsed_pages.append(_extract_single_page(page_div, index))

        return {
            "title": title,
            "toc": toc_tree,
            "pages": parsed_pages,
        }
    finally:
        soup.decompose()
