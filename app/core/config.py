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
    upstage_query_embedding_model: str = "solar-embedding-2-query"
    upstage_passage_embedding_model: str = "solar-embedding-2-passage"
    upstage_embedding_timeout_seconds: float = Field(default=10.0, gt=0)
    upstage_chat_model: str = "solar-pro3"
    upstage_chat_timeout_seconds: float = Field(default=20.0, gt=0)


    d102_embedding_dimension: int = 4096
    # 온톨로지 검색의 초기 제안값. 실제 인덱스 및 평가 결과에 맞춰 조정한다.
    ontology_activity_index: str = "activity_embedding_idx"
    ontology_embedding_property: str = "embedding"
    ontology_embedding_dimension: int = Field(default=1024, gt=0)
    ontology_candidate_min_score: float = Field(default=0.60, ge=0, le=1)
    ontology_match_min_score: float = Field(default=0.85, ge=0, le=1)
    ontology_match_min_margin: float = Field(default=0.08, gt=0, le=1)
    ontology_candidate_limit: int = Field(default=5, ge=2, le=20)
    ontology_search_top_k: int = Field(default=50, ge=2, le=1000)
    ontology_search_max_top_k: int = Field(default=1000, ge=2, le=10000)
    ontology_actions_per_activity: int = Field(default=20, ge=1, le=100)
    recommendation_knowledge_write_enabled: bool = True

    @model_validator(mode="after")
    def validate_ontology_search(self) -> "Settings":
        if self.ontology_candidate_min_score > self.ontology_match_min_score:
            raise ValueError("Candidate threshold must not exceed match threshold.")
        if self.ontology_search_top_k < self.ontology_candidate_limit:
            raise ValueError("Search top-k must cover the candidate limit.")
        if self.ontology_search_max_top_k < self.ontology_search_top_k:
            raise ValueError("Maximum search window must cover initial top-k.")
        return self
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
