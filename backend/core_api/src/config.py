from pydantic import BaseModel, HttpUrl, SecretStr
"""
Файл с конфигурацией
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class OIDCProvider(BaseModel):
    name: str
    issuer: HttpUrl
    client_id: str
    client_secret: SecretStr


class Settings(BaseSettings):
	database_url: str = "postgresql://postgres:postgres@db:5432/core_api"
	game_cookie_secure: bool = False
	jwt_secret: str = "change-me-in-production-use-a-strong-secret"
	jwt_algorithm: str = "HS256"
	access_token_expire_minutes: int = 30
	refresh_token_expire_days: int = 30

	purge_legacy_games: bool = False
	public_origin: str = "http://localhost:5173"
	smtp_host: str = ""
	smtp_port: int = 587
	smtp_from: str = ""
	smtp_username: str = ""
	smtp_password: SecretStr = SecretStr("")
	smtp_ssl: bool = False
	smtp_starttls: bool = True
	oidc_providers: dict[str, OIDCProvider] = {}

	model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", env_ignore_empty=True, extra="ignore")


# Объект для глобального доступа
settings = Settings()
