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
        default=(
            "postgresql+psycopg://style_rotation:style_rotation@localhost:5432/style_rotation_v024"
        )
    )
    log_level: str = "INFO"
    catalog_publisher_actor: str = "local_researcher"
    api_actor_key: str = "local"
    api_operator_enabled: bool = True
    maintenance_read_only: bool = False
    data_root: str = "data/v024"
    factor_cache_directory: str = "data/v024/factor-cache"
    signal_cache_directory: str = "data/v024/signal-cache"
    experiment_maximum_concurrent_tasks: int = Field(default=1, ge=1, le=8)
    experiment_maximum_attempts: int = Field(default=2, ge=1, le=3)
    experiment_input_cache_maximum_bundles: int = Field(default=1, ge=1, le=4)
    product_scheduler_poll_seconds: float = Field(default=300.0, ge=1.0, le=86400.0)
    product_data_refresh_timeout_seconds: float = Field(
        default=1800.0,
        ge=30.0,
        le=7200.0,
    )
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
