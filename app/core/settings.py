from pydantic import AnyHttpUrl, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", extra="ignore", hide_input_in_errors=True
    )

    database_url: SecretStr
    sarvam_api_key: SecretStr | None = None
    internal_mcp: bool = False
    genie_live: bool = False
    verified_balance: float | None = None
    public_origin: AnyHttpUrl = AnyHttpUrl("https://localhost:8000")

    @field_validator("public_origin")
    @classmethod
    def validate_origin(cls, url: AnyHttpUrl) -> AnyHttpUrl:
        if url.username or url.password or url.query or url.fragment or url.path != "/":
            raise ValueError("Set a single public origin without a path")
        if url.scheme != "https" and url.host not in {"localhost", "127.0.0.1"}:
            raise ValueError("Use HTTPS outside local development")
        return url
