from pydantic_settings import BaseSettings, SettingsConfigDict


class GhaemiyehSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="GHAEMIYEH_",
        extra="ignore",
    )

    SITE_NAME: str = "ghaemiyeh"
    BASE_URL: str = "https://ghaemiyeh.com"
    CATEGORY_PAGE_URL: str = "https://ghaemiyeh.com/category-page"
    USER_AGENT: str = "Mozilla/5.0 (compatible; ResearchCrawler/1.0)"
    REQUEST_TIMEOUT: int = 45
    REQUEST_DELAY: float = 0.2
    MAX_RETRIES: int = 5
    MAX_DISCOVERY_PAGES: int = 5000
    IS_RESPECT_ROBOTS: bool = False

    CHUNK_TARGET_TOKENS: int = 450
    CHUNK_MAX_TOKENS: int = 650
    CHUNK_OVERLAP_TOKENS: int = 60

    SQLITE_PATH: str = "data/ghaemiyeh.sqlite3"
    OUTPUT_DIR: str = "output/ghaemiyeh"
    IS_CRAWL_ALL_ENABLED: bool = True
    LOG_LEVEL: str = "INFO"


settings = GhaemiyehSettings()
