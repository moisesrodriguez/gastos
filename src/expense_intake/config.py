"""Settings, split per process so each one only needs its own credentials."""

from pydantic import PositiveFloat, PositiveInt, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

OWNER_ROLE = "expense_owner"
PUBLIC_ROLE = "app_public"
INTERNAL_ROLE = "app_internal"
WORKER_ROLE = "app_worker"

MINUTE = 60
HOUR = 60 * MINUTE
# Nine attempts over almost three days.
RETRY_DELAYS_SECONDS = [
    1 * MINUTE,
    5 * MINUTE,
    30 * MINUTE,
    2 * HOUR,
    6 * HOUR,
    12 * HOUR,
    24 * HOUR,
    24 * HOUR,
]


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    postgres_host: str = "localhost"
    postgres_port: int = 5433
    postgres_db: str = "expense_intake"

    def database_url(self, role: str, password: SecretStr) -> URL:
        return URL.create(
            "postgresql+psycopg",
            username=role,
            password=password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )


class AdminSettings(DatabaseSettings):
    """Used by the CLI only: migrations, roles and company management."""

    owner_db_password: SecretStr
    public_db_password: SecretStr
    internal_db_password: SecretStr
    worker_db_password: SecretStr

    @property
    def url(self) -> URL:
        return self.database_url(OWNER_ROLE, self.owner_db_password)

    @property
    def app_role_passwords(self) -> dict[str, SecretStr]:
        return {
            PUBLIC_ROLE: self.public_db_password,
            INTERNAL_ROLE: self.internal_db_password,
            WORKER_ROLE: self.worker_db_password,
        }


class ServiceSettings(DatabaseSettings):
    """Long-running processes."""

    metrics_port: int = 9100


class WebhookSettings(ServiceSettings):
    webhook_encryption_key: SecretStr
    # Local use only: accepts http and private addresses.
    allow_insecure_webhook_urls: bool = False


class PublicApiSettings(WebhookSettings):
    public_db_password: SecretStr
    # Per company. At this rate, 20,000 expenses held back by an outage take 7 minutes.
    rate_limit_per_second: PositiveFloat = 50
    rate_limit_burst: PositiveInt = 100

    @property
    def url(self) -> URL:
        return self.database_url(PUBLIC_ROLE, self.public_db_password)


class InternalApiSettings(ServiceSettings):
    internal_db_password: SecretStr
    internal_api_token: SecretStr

    @property
    def url(self) -> URL:
        return self.database_url(INTERNAL_ROLE, self.internal_db_password)


class WorkerSettings(WebhookSettings):
    worker_db_password: SecretStr
    webhook_retry_delays_seconds: list[int] = RETRY_DELAYS_SECONDS

    @property
    def url(self) -> URL:
        return self.database_url(WORKER_ROLE, self.worker_db_password)
