import asyncio
import json
import logging
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin

import httpx

from ghaemiyeh.config import settings
from ghaemiyeh.parse import (
    extract_books_from_category_snapshot,
    extract_categories_from_html,
    extract_csrf_token,
    extract_livewire_snapshot,
)

logger = logging.getLogger(__name__)


class GhaemiyehSiteClient:
    def __init__(self) -> None:
        self.http_client = httpx.AsyncClient(
            timeout=settings.REQUEST_TIMEOUT,
            headers={"User-Agent": settings.USER_AGENT},
            follow_redirects=True,
        )
        self.last_request_timestamp: float = 0.0

    async def close(self) -> None:
        await self.http_client.aclose()

    async def _respect_rate_limit(self) -> None:
        loop_time = asyncio.get_running_loop().time()
        elapsed = loop_time - self.last_request_timestamp
        remaining_delay = settings.REQUEST_DELAY - elapsed
        if remaining_delay > 0:
            await asyncio.sleep(remaining_delay)

    async def _request_with_retry(
        self,
        method: str,
        url: str,
        **kwargs: Any,
    ) -> httpx.Response:
        for attempt_index in range(settings.MAX_RETRIES):
            try:
                await self._respect_rate_limit()
                response = await self.http_client.request(method, url, **kwargs)
                self.last_request_timestamp = asyncio.get_running_loop().time()

                if response.status_code == 429:
                    retry_after_header = response.headers.get("Retry-After", "").strip()
                    if retry_after_header.isdigit():
                        backoff_seconds = min(65, max(5, int(retry_after_header) + 1))
                    else:
                        backoff_seconds = min(60, 10 * (attempt_index + 1))
                    logger.warning(
                        "HTTP 429 for %s. Retrying in %s seconds...",
                        url,
                        backoff_seconds,
                    )
                    await asyncio.sleep(backoff_seconds)
                    continue

                if response.status_code in (500, 502, 503, 504):
                    backoff_seconds = min(30, 2 ** attempt_index)
                    logger.warning(
                        "HTTP %s for %s. Retrying in %s seconds...",
                        response.status_code,
                        url,
                        backoff_seconds,
                    )
                    await asyncio.sleep(backoff_seconds)
                    continue

                if 400 <= response.status_code < 500:
                    response.raise_for_status()

                response.raise_for_status()
                return response

            except httpx.HTTPStatusError as status_error:
                if 400 <= status_error.response.status_code < 500 and status_error.response.status_code != 429:
                    raise
                if attempt_index + 1 == settings.MAX_RETRIES:
                    logger.error("Request failed after %s retries: %s (%s)", settings.MAX_RETRIES, url, status_error)
                    raise
                backoff_seconds = min(30, 2 ** attempt_index)
                await asyncio.sleep(backoff_seconds)

            except httpx.HTTPError as http_error:
                if attempt_index + 1 == settings.MAX_RETRIES:
                    logger.error("Request failed after %s retries: %s (%s)", settings.MAX_RETRIES, url, http_error)
                    raise
                backoff_seconds = min(30, 2 ** attempt_index)
                logger.warning(
                    "HTTP error on %s: %s. Retrying in %s seconds...",
                    url,
                    http_error,
                    backoff_seconds,
                )
                await asyncio.sleep(backoff_seconds)

        raise RuntimeError(f"Request permanently failed for URL: {url}")

    async def fetch_html(self, url: str) -> str:
        response = await self._request_with_retry("GET", url)
        return response.text

    async def fetch_binary(self, url: str) -> bytes:
        response = await self._request_with_retry("GET", url)
        return response.content

    async def fetch_book_info_api(self, source_id: str) -> Optional[Dict[str, Any]]:
        api_url = urljoin(settings.BASE_URL, f"/api/library/ebook-reader/get-book-info/{source_id}")
        try:
            response = await self._request_with_retry(
                "GET",
                api_url,
                headers={"Accept": "application/json"},
            )
            return response.json()
        except Exception as error:
            logger.debug("Could not fetch API book info for %s: %s", source_id, error)
            return None

    async def fetch_reader_page(self, source_id: str, section_id: int, page_number: int) -> Optional[Dict[str, Any]]:
        api_url = urljoin(settings.BASE_URL, f"/api/library/ebook-reader/get-page/{source_id}")
        response = await self._request_with_retry(
            "GET",
            api_url,
            params={"page": page_number, "sectionId": section_id},
            headers={"Accept": "application/json"},
        )
        return response.json()

    async def list_categories(self, category_id: Optional[str] = None) -> List[Dict[str, str]]:
        target_url = settings.CATEGORY_PAGE_URL
        if category_id:
            target_url = f"{settings.CATEGORY_PAGE_URL}?category[id]={category_id}"
        html_content = await self.fetch_html(target_url)
        return extract_categories_from_html(html_content)

    async def discover_books(
        self,
        category_id: Optional[str] = None,
        max_books: int = 0,
    ) -> List[Dict[str, Any]]:
        target_url = settings.CATEGORY_PAGE_URL
        if category_id:
            target_url = f"{settings.CATEGORY_PAGE_URL}?category[id]={category_id}"

        initial_html = await self.fetch_html(target_url)
        csrf_token = extract_csrf_token(initial_html)
        snapshot_str = extract_livewire_snapshot(initial_html, "components.category-page")
        if not snapshot_str:
            raise RuntimeError(f"Could not find category-page Livewire snapshot at {target_url}")

        discovered_by_id: Dict[str, Dict[str, Any]] = {}
        books, has_more = extract_books_from_category_snapshot(snapshot_str, settings.BASE_URL)
        for book in books:
            discovered_by_id[book["source_id"]] = book

        if max_books > 0 and len(discovered_by_id) >= max_books:
            return list(discovered_by_id.values())[:max_books]

        livewire_url = urljoin(settings.BASE_URL, "/livewire/update")
        page_iterations = 0
        batch_per_page = 500 if (max_books == 0 or max_books >= 200) else 20

        while has_more and csrf_token and page_iterations < settings.MAX_DISCOVERY_PAGES:
            page_iterations += 1
            payload = {
                "_token": csrf_token,
                "components": [
                    {
                        "snapshot": snapshot_str,
                        "updates": {"perPage": batch_per_page} if batch_per_page > 20 else {},
                        "calls": [{"path": "", "method": "loadMore", "params": []}],
                    }
                ],
            }
            response = await self._request_with_retry(
                "POST",
                livewire_url,
                json=payload,
                headers={
                    "X-Livewire": "true",
                    "X-CSRF-TOKEN": csrf_token,
                    "Accept": "application/json",
                },
            )
            response_data = response.json()
            components = response_data.get("components", [])
            if not components:
                break

            snapshot_str = components[0].get("snapshot", "")
            if not snapshot_str:
                break

            new_books, has_more = extract_books_from_category_snapshot(snapshot_str, settings.BASE_URL)
            previous_count = len(discovered_by_id)
            for book in new_books:
                discovered_by_id[book["source_id"]] = book

            logger.info(
                "Discovered %s books so far (iteration %s, has_more=%s)",
                len(discovered_by_id),
                page_iterations,
                has_more,
            )

            if max_books > 0 and len(discovered_by_id) >= max_books:
                break

            if len(discovered_by_id) == previous_count:
                break

        result_list = list(discovered_by_id.values())
        if max_books > 0:
            return result_list[:max_books]
        return result_list

    async def fetch_show_book_html(self, source_id: str) -> str:
        book_url = urljoin(settings.BASE_URL, f"/show-book/{source_id}")
        return await self.fetch_html(book_url)
