from functools import lru_cache

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL

# A urlsafe-base64 secret made from 32 random bytes (256 bits) is 43 characters.
MIN_JWT_SECRET_LENGTH = 43

# Words that show a secret was copied from an example file instead of generated.
_PLACEHOLDER_WORDS = (
    "changeme",
    "change-me",
    "change_me",
    "replace",
    "placeholder",
    "example",
    "yoursecret",
    "your-secret",
    "your_secret",
    "secret",
    "password",
    "dummy",
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8-sig",
        extra="ignore",
    )

    app_name: str = "High-volume Travel Search API"
    app_version: str = "0.1.0"
    environment: str = "development"
    debug: bool = False

    db_host: str = "localhost"
    db_port: int = 5432
    db_name: str = "travel_search"
    db_user: str
    db_password: SecretStr

    # --- JWT authentication (Day 4) -------------------------------------
    # The secret is optional here so the app (and /health) can still start
    # without it. Anything that signs or verifies a token calls
    # jwt_secret_problem() first and refuses to continue if it is not None.
    jwt_secret_key: SecretStr | None = None
    jwt_access_token_expire_minutes: int = Field(default=30, ge=1, le=1440)
    jwt_issuer: str = Field(default="travel-search-api", min_length=1, max_length=100)
    jwt_audience: str = Field(default="travel-search-clients", min_length=1, max_length=100)

    @field_validator("jwt_issuer", "jwt_audience")
    @classmethod
    def _must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value

    @property
    def database_url(self) -> URL:
        return URL.create(
            drivername="postgresql+psycopg",
            username=self.db_user,
            password=self.db_password.get_secret_value(),
            host=self.db_host,
            port=self.db_port,
            database=self.db_name,
        )

    def jwt_secret_problem(self) -> str | None:
        """Return why the JWT secret cannot be used, or None if it is acceptable.

        The returned text never contains the secret itself. Length and variety
        checks are heuristics, not proof of entropy; use secrets.token_urlsafe(48).
        """
        secret = self.jwt_secret_key.get_secret_value() if self.jwt_secret_key else ""
        if not secret.strip():
            return "JWT_SECRET_KEY is not set."
        lowered = secret.lower()
        if any(word in lowered for word in _PLACEHOLDER_WORDS):
            return "JWT_SECRET_KEY looks like a placeholder; generate a random value."
        if len(secret) < MIN_JWT_SECRET_LENGTH:
            return f"JWT_SECRET_KEY must be at least {MIN_JWT_SECRET_LENGTH} characters; use a cryptographically generated secret."
        if len(set(secret)) < 12:
            return "JWT_SECRET_KEY has too little variety; generate a random value."
        return None


@lru_cache
def get_settings() -> Settings:
    return Settings()
