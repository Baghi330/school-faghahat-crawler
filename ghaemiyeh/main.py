import argparse
import asyncio
import json
import logging
import re
import shutil
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin

from ghaemiyeh.config import settings
from ghaemiyeh.crawler import GhaemiyehBookCrawler
from ghaemiyeh.db import DatabaseManager
from ghaemiyeh.parse import extract_show_book_metadata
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


def prompt_for_start_book_id(cli_value: Optional[int] = None) -> int:
    if cli_value is not None and cli_value > 0:
        return cli_value

    output_books_directory = Path(settings.OUTPUT_DIR) / "books"
    existing_numeric_ids = []
    if output_books_directory.exists():
        for entry in output_books_directory.iterdir():
            if entry.is_dir() and entry.name.isdigit():
                existing_numeric_ids.append(int(entry.name))

    suggested_start_id = (max(existing_numeric_ids) + 1) if existing_numeric_ids else 1000000
    prompt_text = f"شناسه عددی شروع کتاب (book_id) را وارد کنید [پیش‌فرض: {suggested_start_id}]: "
    try:
        user_input = normalize_numeric_string(input(prompt_text))
        if user_input.isdigit():
            return int(user_input)
    except (EOFError, KeyboardInterrupt):
        pass

    return suggested_start_id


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


async def run_list_categories() -> None:
    site_client = GhaemiyehSiteClient()
    try:
        categories = await site_client.list_categories()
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
        resolved_book_id = assigned_book_id
        if not resolved_book_id and not should_resume:
            resolved_book_id = str(prompt_for_start_book_id())

        result = await crawler.crawl_book(
            source_book_id=source_book_id,
            assigned_book_id=resolved_book_id,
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
    start_book_id: Optional[int],
) -> None:
    next_book_id = prompt_for_start_book_id(start_book_id)
    database = DatabaseManager()
    site_client = GhaemiyehSiteClient()
    crawler = GhaemiyehBookCrawler(database=database, site_client=site_client)
    try:
        discovered_books = await site_client.discover_books(category_id=category_id, max_books=limit)
        logger.info("Starting batch crawl for %s books (starting book_id=%s)...", len(discovered_books), next_book_id)
        for book in discovered_books:
            source_id = book["source_id"]
            if should_resume and database.is_book_completed(source_id):
                logger.info("Skipping already completed book source_id=%s", source_id)
                continue

            existing_book_id = database.get_existing_book_id(source_id) if should_resume else None
            target_book_id = existing_book_id or str(next_book_id)
            try:
                await crawler.crawl_book(
                    source_book_id=source_id,
                    assigned_book_id=target_book_id,
                    should_resume=should_resume,
                )
                if not existing_book_id:
                    next_book_id += 1
            except Exception as error:
                logger.error("Failed crawling book source_id=%s: %s", source_id, error)
    finally:
        await site_client.close()
        database.close()


async def run_download_covers(limit: int) -> None:
    database = DatabaseManager()
    site_client = GhaemiyehSiteClient()
    crawler = GhaemiyehBookCrawler(database=database, site_client=site_client)
    downloaded_count = 0
    try:
        books = database.list_books(limit=0)
        for book in books:
            book_id = book.get("book_id")
            source_id = str(book.get("source_id") or "").strip()
            if not book_id or not source_id:
                continue

            book_dir = Path(settings.OUTPUT_DIR) / "books" / str(book_id)
            if not book_dir.exists() or any(book_dir.glob("cover.*")):
                continue

            try:
                api_info = await site_client.fetch_book_info_api(source_id)
                cover_url = api_info.get("cover") if api_info else None
                if not cover_url:
                    show_html = await site_client.fetch_show_book_html(source_id)
                    meta = extract_show_book_metadata(show_html, settings.BASE_URL)
                    cover_url = meta.get("cover_url")
                if cover_url:
                    cover_url = urljoin(settings.BASE_URL, str(cover_url).strip())
                    await crawler._download_cover_image(cover_url, book_dir)
                    if any(book_dir.glob("cover.*")):
                        downloaded_count += 1
                        logger.info("Downloaded cover for book_id=%s (source=%s)", book_id, source_id)
                if limit > 0 and downloaded_count >= limit:
                    break
            except Exception as error:
                logger.warning("Failed downloading cover for book_id=%s (source=%s): %s", book_id, source_id, error)
        logger.info("Finished downloading missing covers: total=%s", downloaded_count)
    finally:
        await site_client.close()
        database.close()


def run_rebuild_db() -> None:
    db_path = Path(settings.SQLITE_PATH)
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(str(db_path) + suffix)
        if candidate.exists():
            backup_path = Path(str(candidate) + ".corrupt.bak")
            shutil.move(str(candidate), str(backup_path))
            logger.info("Moved existing database file %s -> %s", candidate, backup_path)

    database = DatabaseManager()
    books_root = Path(settings.OUTPUT_DIR) / "books"
    restored_count = 0
    try:
        if books_root.exists():
            for book_dir in sorted(books_root.iterdir()):
                if not book_dir.is_dir():
                    continue
                book_json_path = book_dir / "book.json"
                if not book_json_path.exists():
                    book_json_path = book_dir / "book_v0.json"
                if not book_json_path.exists():
                    continue

                try:
                    book_data = json.loads(book_json_path.read_text(encoding="utf-8"))
                    ref_url = str(book_data.get("ref_url") or "")
                    source_match = re.search(r"/show-book/(\d+)", ref_url)
                    if not source_match:
                        continue
                    source_id = source_match.group(1)
                    book_id = str(book_data.get("book_id") or book_dir.name)
                    title = str(book_data.get("book_title") or "")
                    author = str(book_data.get("author") or "")
                    category = str(book_data.get("main_type") or "")

                    database.register_book(
                        source_id=source_id,
                        title=title,
                        author=author,
                        url=ref_url,
                        category=category,
                        assigned_book_id=book_id,
                    )

                    jsonl_path = book_dir / "volume_000.jsonl"
                    if jsonl_path.exists():
                        with open(jsonl_path, "r", encoding="utf-8") as jsonl_file:
                            first_line = jsonl_file.readline().strip()
                        if first_line:
                            first_record = json.loads(first_line)
                            chunk_id = str(first_record.get("id") or "")
                            if "_" in chunk_id:
                                database.get_or_set_document_prefix(source_id, chunk_id.split("_", 1)[0])

                    restored_count += 1
                except Exception as error:
                    logger.warning("Skipping %s during rebuild: %s", book_dir.name, error)

        logger.info("Rebuilt SQLite database at %s with %s books from %s", settings.SQLITE_PATH, restored_count, books_root)
    finally:
        database.close()


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Ghaemiyeh Digital Library Crawler")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("list-categories", help="List available categories on ghaemiyeh.com")

    discover_parser = subparsers.add_parser("discover", help="Discover books from category-page")
    discover_parser.add_argument("--category-id", type=str, default=None, help="Optional category ID")
    discover_parser.add_argument("--limit", type=int, default=0, help="Max books to discover (0 = no limit)")

    list_parser = subparsers.add_parser("list-books", help="List discovered books from SQLite")
    list_parser.add_argument("--limit", type=int, default=50, help="Max rows to display")

    crawl_parser = subparsers.add_parser("crawl", help="Crawl a single book by source_book_id")
    crawl_parser.add_argument("--source-book-id", required=True, type=str, help="Book ID on ghaemiyeh.com")
    crawl_parser.add_argument("--book-id", type=str, default=None, help="Optional internal book ID")
    crawl_parser.add_argument("--category", type=str, default="", help="Optional category override")

    resume_parser = subparsers.add_parser("resume", help="Resume crawling a single book")
    resume_parser.add_argument("--source-book-id", required=True, type=str, help="Book ID on ghaemiyeh.com")
    resume_parser.add_argument("--book-id", type=str, default=None, help="Optional internal book ID")
    resume_parser.add_argument("--category", type=str, default="", help="Optional category override")

    crawl_all_parser = subparsers.add_parser("crawl-all", help="Discover and crawl books")
    crawl_all_parser.add_argument("--category-id", type=str, default=None, help="Optional category ID")
    crawl_all_parser.add_argument("--limit", type=int, default=0, help="Max books to crawl")
    crawl_all_parser.add_argument("--start-id", type=int, default=None, help="Starting internal book_id")
    crawl_all_parser.add_argument("--no-resume", action="store_true", help="Re-crawl completed books")

    covers_parser = subparsers.add_parser("download-covers", help="Download missing cover images for existing books")
    covers_parser.add_argument("--limit", type=int, default=0, help="Max covers to download (0 = no limit)")

    rebuild_parser = subparsers.add_parser("rebuild-db", help="Rebuild corrupted SQLite database from existing output books")
    rebuild_parser.add_argument("--category-id", type=str, default=None, help="Optional category ID (e.g. 48953 for Arabic)")

    for subparser in (discover_parser, list_parser, crawl_parser, resume_parser, crawl_all_parser, covers_parser, rebuild_parser):
        subparser.add_argument("--output-dir", type=str, default=None, help="Custom output directory")
        subparser.add_argument("--db-path", type=str, default=None, help="Custom SQLite database path")

    return parser


def apply_storage_overrides(args: argparse.Namespace) -> None:
    custom_output_dir = getattr(args, "output_dir", None)
    custom_db_path = getattr(args, "db_path", None)
    category_id = getattr(args, "category_id", None)

    if custom_output_dir:
        settings.OUTPUT_DIR = custom_output_dir
        if not custom_db_path:
            folder_name = Path(custom_output_dir).name or "ghaemiyeh_custom"
            settings.SQLITE_PATH = f"data/{folder_name}.sqlite3"
    elif category_id == "48953":
        settings.OUTPUT_DIR = "output/ghaemiyeh_arabic"
        if not custom_db_path:
            settings.SQLITE_PATH = "data/ghaemiyeh_arabic.sqlite3"

    if custom_db_path:
        settings.SQLITE_PATH = custom_db_path


def main() -> None:
    configure_logging()
    parser = build_argument_parser()
    args = parser.parse_args()
    apply_storage_overrides(args)

    if args.command == "list-categories":
        asyncio.run(run_list_categories())
    elif args.command == "discover":
        asyncio.run(run_discover(category_id=args.category_id, limit=args.limit))
    elif args.command == "list-books":
        asyncio.run(run_list_books(limit=args.limit))
    elif args.command == "crawl":
        asyncio.run(
            run_crawl_single(
                source_book_id=args.source_book_id,
                assigned_book_id=args.book_id,
                category=args.category,
                should_resume=False,
            )
        )
    elif args.command == "resume":
        asyncio.run(
            run_crawl_single(
                source_book_id=args.source_book_id,
                assigned_book_id=args.book_id,
                category=args.category,
                should_resume=True,
            )
        )
    elif args.command == "crawl-all":
        asyncio.run(
            run_crawl_batch(
                category_id=args.category_id,
                limit=args.limit,
                should_resume=not args.no_resume,
                start_book_id=args.start_id,
            )
        )
    elif args.command == "download-covers":
        asyncio.run(run_download_covers(limit=args.limit))
    elif args.command == "rebuild-db":
        run_rebuild_db()


if __name__ == "__main__":
    main()
