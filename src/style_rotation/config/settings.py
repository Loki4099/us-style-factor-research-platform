from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from style_rotation.config.current_release import current_release_manifest


class Settings(BaseSettings):
    """Validated runtime settings loaded from environment variables or `.env`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="STYLE_ROTATION_",
        extra="ignore",
        frozen=True,
    )

    environment: str = "local"
    database_url: str = Field(
        default="postgresql+psycopg://style_rotation:style_rotation@localhost:5432/style_rotation"
    )
    log_level: str = "INFO"
    catalog_publisher_actor: str = "local_researcher"
    api_actor_key: str = "local"
    api_operator_enabled: bool = True
    v022_local_development_enabled: bool = False
    cell_result_directory: str = "artifacts/cell_result_payloads"
    signal_export_directory: str = "artifacts/signal_research_exports"
    v022_payload_directory: str = "artifacts/v022_payloads"
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    yahoo_timeout_seconds: float = 30.0
    fred_timeout_seconds: float = 30.0
    fred_csv_url: str = "https://fred.stlouisfed.org/graph/fredgraph.csv"

    @property
    def system_version(self) -> str:
        """The application version is release identity, never an environment override."""

        return current_release_manifest().system_version


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
