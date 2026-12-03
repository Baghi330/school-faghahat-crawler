import argparse
import asyncio
import json
import logging
import re
from pathlib import Path
from typing import Dict, List, Optional, Union

from ghaemiyeh.config import settings
from ghaemiyeh.crawler import GhaemiyehBookCrawler
from ghaemiyeh.db import DatabaseManager
from ghaemiyeh.site import GhaemiyehSiteClient

logger = logging.getLogger("ghaemiyeh_crawler")


def configure_logging() -> None:
    logging.basicConfig(
        level=getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )


def normalize_numeric_string(raw_text: str) -> str:
    persian_arabic_digits = "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩"
    ascii_digits = "01234567890123456789"
    translation_table = str.maketrans(persian_arabic_digits, ascii_digits)
    return raw_text.translate(translation_table).strip()


def prompt_for_start_book_id(cli_value: Optional[Union[str, int]] = None) -> int:
    if cli_value:
        normalized_cli_value = normalize_numeric_string(str(cli_value))
        if normalized_cli_value.isdigit() and int(normalized_cli_value) > 0:
            return int(normalized_cli_value)

    output_books_directory = Path(settings.OUTPUT_DIR) / "books"
    existing_numeric_ids = []
    if output_books_directory.exists():
        for entry in output_books_directory.iterdir():
            if entry.is_dir() and entry.name.isdigit():
                existing_numeric_ids.append(int(entry.name))

    suggested_start_id = (max(existing_numeric_ids) + 1) if existing_numeric_ids else 1000000

    prompt_text = f"شناسه عددی کتاب (book_id) را وارد کنید [پیش‌فرض: {suggested_start_id}]: "
    try:
        user_input = normalize_numeric_string(input(prompt_text))
        if user_input.isdigit() and int(user_input) > 0:
            return int(user_input)
    except (EOFError, KeyboardInterrupt):
        pass

    return suggested_start_id


def normalize_category_name(raw_name: str) -> str:
    cleaned_name = normalize_numeric_string(raw_name)
    cleaned_name = re.sub(r"^\d+\s*[-–—.]\s*", "", cleaned_name)
    cleaned_name = cleaned_name.replace("_", " ").replace("-", " ")
    return " ".join(cleaned_name.split())


def find_category_by_name(
    categories: List[Dict[str, str]],
    requested_name: str,
) -> Optional[Dict[str, str]]:
    normalized_requested = normalize_category_name(requested_name)
    if not normalized_requested:
        return None

    for category in categories:
        if normalize_category_name(category["name"]) == normalized_requested:
            return category

    for category in categories:
        normalized_category = normalize_category_name(category["name"])
        if normalized_requested in normalized_category or normalized_category in normalized_requested:
            return category

    return None


async def resolve_category(
    site_client: GhaemiyehSiteClient,
    raw_input: str,
    parent_category_id: Optional[str] = None,
    should_search_children: bool = False,
) -> Optional[Dict[str, str]]:
    normalized_input = normalize_numeric_string(raw_input)
    if normalized_input.isdigit():
        return {"id": normalized_input, "name": raw_input}

    categories = await site_client.list_categories(category_id=parent_category_id)
    matched_category = find_category_by_name(categories, raw_input)
    if matched_category or not should_search_children:
        return matched_category

    preferred_root_name = "کتب فارسی"
    prioritized_categories = sorted(
        categories,
        key=lambda category: 0 if preferred_root_name in normalize_category_name(category["name"]) else 1,
    )
    for root_category in prioritized_categories:
        child_categories = await site_client.list_categories(category_id=root_category["id"])
        matched_category = find_category_by_name(child_categories, raw_input)
        if matched_category:
            return matched_category

    return None


async def run_discover(category_id: Optional[str], limit: int) -> None:
    database = DatabaseManager()
    site_client = GhaemiyehSiteClient()
    try:
        discovered_books = await site_client.discover_books(category_id=category_id, max_books=limit)
        for book in discovered_books:
            database.register_book(
                source_id=book["source_id"],
                title=book.get("title", ""),
                author=book.get("author", ""),
                url=book.get("url", ""),
            )
            database.register_discovered_url(book.get("url", ""), book["source_id"])
        logger.info("Discovered and registered %s books in %s", len(discovered_books), settings.SQLITE_PATH)
    finally:
        await site_client.close()
        database.close()


async def run_list_categories(category_id: Optional[str] = None) -> None:
    site_client = GhaemiyehSiteClient()
    try:
        categories = await site_client.list_categories(category_id=category_id)
        logger.info("Found %s categories:", len(categories))
        for category in categories:
            logger.info("  id=%s | name=%s", category["id"], category["name"])
    finally:
        await site_client.close()


async def run_list_books(limit: int) -> None:
    database = DatabaseManager()
    try:
        books = database.list_books(limit=limit)
        logger.info("Registered books count: %s", len(books))
        for book in books:
            logger.info(
                "  book_id=%s | source_id=%s | title=%s | author=%s",
                book.get("book_id"),
                book.get("source_id"),
                book.get("title"),
                book.get("author"),
            )
    finally:
        database.close()


async def run_crawl_single(
    source_book_id: str,
    assigned_book_id: Optional[str],
    category: str,
    should_resume: bool,
) -> None:
    database = DatabaseManager()
    site_client = GhaemiyehSiteClient()
    crawler = GhaemiyehBookCrawler(database=database, site_client=site_client)
    try:
        result = await crawler.crawl_book(
            source_book_id=source_book_id,
            assigned_book_id=assigned_book_id,
            book_category=category,
            should_resume=should_resume,
        )
        logger.info("Crawl result: %s", json.dumps(result, ensure_ascii=False))
    finally:
        await site_client.close()
        database.close()


async def run_crawl_batch(
    category_id: Optional[str],
    limit: int,
    should_resume: bool,
    start_book_id: int,
) -> None:
    database = DatabaseManager()
    site_client = GhaemiyehSiteClient()
    crawler = GhaemiyehBookCrawler(database=database, site_client=site_client)
    try:
        discovered_books = await site_client.discover_books(category_id=category_id, max_books=limit)
        logger.info(
            "Starting batch crawl for %s books (Starting Book ID: %s)...",
            len(discovered_books),
            start_book_id,
        )
        assigned_book_id_counter = start_book_id
        for book in discovered_books:
            source_id = book["source_id"]
            if should_resume and database.is_book_completed(source_id):
                logger.info("Skipping already completed book source_id=%s", source_id)
                continue
            try:
                current_book_id = str(assigned_book_id_counter)
                logger.info(
                    "Crawling source_id=%s with book_id=%s...",
                    source_id,
                    current_book_id,
                )
                await crawler.crawl_book(
                    source_book_id=source_id,
                    assigned_book_id=current_book_id,
                    should_resume=should_resume,
                )
                assigned_book_id_counter += 1
            except Exception as error:
                logger.error("Failed crawling book source_id=%s: %s", source_id, error)
    finally:
        await site_client.close()
        database.close()


async def run_crawl_category(
    category_input: str,
    sub_category_input: Optional[str],
    limit: int,
    should_resume: bool,
    start_book_id: Optional[int],
) -> None:
    site_client = GhaemiyehSiteClient()
    try:
        main_category = await resolve_category(
            site_client,
            category_input,
            should_search_children=True,
        )
        if not main_category:
            logger.error(
                "Category '%s' not found. Run list-categories to see available categories.",
                category_input,
            )
            return

        target_category = main_category
        if sub_category_input:
            sub_category = await resolve_category(
                site_client,
                sub_category_input,
                parent_category_id=main_category["id"],
            )
            if not sub_category:
                logger.error(
                    "Sub-category '%s' not found under category '%s' (id=%s).",
                    sub_category_input,
                    main_category["name"],
                    main_category["id"],
                )
                return
            target_category = sub_category

        logger.info(
            "Resolved category to '%s' (id=%s)",
            target_category["name"],
            target_category["id"],
        )
    finally:
        await site_client.close()

    resolved_start_book_id = prompt_for_start_book_id(start_book_id)
    await run_crawl_batch(
        category_id=target_category["id"],
        limit=limit,
        should_resume=should_resume,
        start_book_id=resolved_start_book_id,
    )


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Ghaemiyeh Digital Library Crawler")
    subparsers = parser.add_subparsers(dest="command", required=True)

    list_categories_parser = subparsers.add_parser("list-categories", help="List available categories on ghaemiyeh.com")
    list_categories_parser.add_argument(
        "--category-id",
        type=str,
        default=None,
        help="List sub-categories of this category ID",
    )

    discover_parser = subparsers.add_parser("discover", help="Discover books from category-page")
    discover_parser.add_argument("--category-id", type=str, default=None, help="Optional category ID")
    discover_parser.add_argument("--limit", type=int, default=0, help="Max books to discover (0 = no limit)")

    list_parser = subparsers.add_parser("list-books", help="List discovered books from SQLite")
    list_parser.add_argument("--limit", type=int, default=50, help="Max rows to display")

    crawl_parser = subparsers.add_parser("crawl", help="Crawl a single book by source_book_id")
    crawl_parser.add_argument("--source-book-id", required=True, type=str, help="Book ID on ghaemiyeh.com")
    crawl_parser.add_argument("--book-id", "--start-book-id", dest="book_id", type=str, default=None, help="Optional internal book ID")
    crawl_parser.add_argument("--category", type=str, default="", help="Optional category override")

    resume_parser = subparsers.add_parser("resume", help="Resume crawling a single book")
    resume_parser.add_argument("--source-book-id", required=True, type=str, help="Book ID on ghaemiyeh.com")
    resume_parser.add_argument("--book-id", "--start-book-id", dest="book_id", type=str, default=None, help="Optional internal book ID")
    resume_parser.add_argument("--category", type=str, default="", help="Optional category override")

    crawl_all_parser = subparsers.add_parser("crawl-all", help="Discover and crawl books")
    crawl_all_parser.add_argument("--category-id", type=str, default=None, help="Optional category ID")
    crawl_all_parser.add_argument("--limit", type=int, default=0, help="Max books to crawl")
    crawl_all_parser.add_argument("--start-book-id", type=int, default=None, help="Starting book ID")
    crawl_all_parser.add_argument("--no-resume", action="store_true", help="Re-crawl completed books")

    category_parser = subparsers.add_parser(
        "crawl-category",
        help="Crawl books in a category and sub-category",
    )
    category_parser.add_argument(
        "--category",
        required=True,
        help="Main category name or ID (e.g. 'کتب فارسی' or 48951)",
    )
    category_parser.add_argument(
        "--sub-category",
        "--subcategory",
        "--sub",
        dest="sub_category",
        type=str,
        default=None,
        help="Sub-category name or ID (e.g. 'اخلاق و تربیت اسلامی' or 52475)",
    )
    category_parser.add_argument("--limit", type=int, default=0, help="Max books to crawl")
    category_parser.add_argument("--start-book-id", type=int, default=None, help="Starting book ID")
    category_parser.add_argument("--no-resume", action="store_true", help="Re-crawl completed books")

    return parser


def main() -> None:
    configure_logging()
    parser = build_argument_parser()
    args = parser.parse_args()

    if args.command == "list-categories":
        asyncio.run(run_list_categories(category_id=args.category_id))
    elif args.command == "discover":
        asyncio.run(run_discover(category_id=args.category_id, limit=args.limit))
    elif args.command == "list-books":
        asyncio.run(run_list_books(limit=args.limit))
    elif args.command == "crawl":
        assigned_book_id = args.book_id or str(prompt_for_start_book_id())
        asyncio.run(
            run_crawl_single(
                source_book_id=args.source_book_id,
                assigned_book_id=assigned_book_id,
                category=args.category,
                should_resume=False,
            )
        )
    elif args.command == "resume":
        assigned_book_id = args.book_id or str(prompt_for_start_book_id())
        asyncio.run(
            run_crawl_single(
                source_book_id=args.source_book_id,
                assigned_book_id=assigned_book_id,
                category=args.category,
                should_resume=True,
            )
        )
    elif args.command == "crawl-all":
        start_book_id = prompt_for_start_book_id(args.start_book_id)
        asyncio.run(
            run_crawl_batch(
                category_id=args.category_id,
                limit=args.limit,
                should_resume=not args.no_resume,
                start_book_id=start_book_id,
            )
        )
    elif args.command == "crawl-category":
        asyncio.run(
            run_crawl_category(
                category_input=args.category,
                sub_category_input=args.sub_category,
                limit=args.limit,
                should_resume=not args.no_resume,
                start_book_id=args.start_book_id,
            )
        )


if __name__ == "__main__":
    main()
