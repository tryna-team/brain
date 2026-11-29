from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "Tryna Brain"
    app_env: str = "local"
    api_v1_prefix: str = "/api/v1"
    api_v2_prefix: str = "/api/v2"
    api_v3_prefix: str = "/api/v3"
    internal_api_key: str | None = None

    # 로컬 OCR 개발 시 외부 서비스 연결 제어
    skip_neo4j_connection: bool = False

    # TODO_INFRA: 임시적 허용 범위 (추후 제거 예정)
    # ALB -> Nginx가 "/ai" 접두사를 떼어내고 FastAPI로 넘기므로, Swagger/OpenAPI가
    # 외부에 노출된 실제 경로를 알 수 있도록 root_path로 되돌려준다. (prod에서만 "/ai")
    # ROOT_PATH 환경변수로 명시하면 APP_ENV 기본값보다 우선한다.
    root_path: str = ""

    @property
    def is_prod(self) -> bool:
        return self.app_env == "prod"

    @property
    def is_local(self) -> bool:
        return self.app_env == "local"

    @model_validator(mode="after")
    def apply_env_defaults(self) -> "Settings":
        if self.is_prod and not self.root_path:
            self.root_path = "/ai"
        return self

    neo4j_uri: str | None = None
    neo4j_username: str | None = None
    neo4j_password: str | None = None
    neo4j_database: str | None = None

    valkey_host: str | None = None
    valkey_port: int = Field(default=6379, ge=1, le=65535)
    valkey_password: str | None = None

    upstage_api_key: str | None = None
    upstage_api_key_multi: str | None = None
    upstage_query_embedding_model: str = "solar-embedding-1-large-query"
    upstage_passage_embedding_model: str = "solar-embedding-1-large-passage"
    upstage_embedding_timeout_seconds: float = Field(default=10.0, gt=0)
    upstage_chat_model: str = "solar-pro3"
    upstage_chat_timeout_seconds: float = Field(default=20.0, gt=0)


    d102_embedding_dimension: int = 4096
    d102_event_type_min_score: float = Field(ge=0.0, le=1.0)
    d102_context_min_score: float = Field(ge=0.0, le=1.0)
    d102_place_type_min_score: float = Field(ge=0.0, le=1.0)
    d102_recommendation_min_score: float = Field(ge=0.0, le=1.0)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",

    )


settings = Settings()
