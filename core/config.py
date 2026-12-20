from pathlib import Path
from typing import Literal
from pydantic import SecretStr

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(BASE_DIR / ".env", BASE_DIR / ".env.local"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Server ---
    host: str = "127.0.0.1"
    port: int = 8090
    reload: bool = False
    development: bool = False
    log_level: str = "INFO"
    cors_origins: list[str] = []
    admin_username: str = ""
    admin_password_hash: SecretStr = SecretStr("")
    device_timezone: str = "Asia/Jakarta"

    @property
    def web_origins(self) -> set[str]:
        origins = {o for o in self.cors_origins if o and o not in {"*", "null"}}
        if self.development:
            origins.update({"http://localhost:3000", "http://127.0.0.1:3000"})
        return origins

    # --- Database ---
    database_path: Path = Path("../data/smart_pot_candidate_v1.sqlite3")

    # --- MQTT ---
    mqtt_enabled: bool = False
    mqtt_host: str = "127.0.0.1"
    mqtt_port: int = 1883
    mqtt_client_id: str = "smart-pot-api"
    mqtt_username: str | None = None
    mqtt_password: str | None = None
    mqtt_tls: bool = False
    mqtt_ca_file: Path | None = None
    mqtt_topic: str = "smart_pot/+/telemetry"
    mqtt_infer_request_topic: str = "smart_pot/cloud/infer/request"
    mqtt_infer_response_topic: str = "smart_pot/cloud/infer/response"

    # --- Model ---
    model_path: Path

    @property
    def resolved_database_path(self) -> Path:
        if self.database_path.is_absolute():
            return self.database_path
        return (BASE_DIR / self.database_path).resolve()

    @property
    def resolved_model_path(self) -> Path:
        if self.model_path.is_absolute():
            return self.model_path
        return (BASE_DIR / self.model_path).resolve()


settings = Settings()
