import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings
from app.core.exceptions import BusinessException
from app.graph.neo4j_client import neo4j_client
from app.graph.repositories.ontology_repo import OntologyLookupError, OntologyRepo
from app.schemas.recommendation.v3.recommendation import EventInput
from app.services.recommendation.ontology_retrieval_service import OntologyRetrievalService
from neo4j.exceptions import DriverError, Neo4jError


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--search", help="검색할 일정 제목. 생략하면 인덱스만 점검")
    parser.add_argument("--owner-id", help="검색 시 필수 사용자 ID")
    args = parser.parse_args()
    if args.search and (not args.owner_id or not args.owner_id.strip() or args.owner_id == "GLOBAL"):
        parser.error("--search requires a non-reserved --owner-id")
    if settings.skip_neo4j_connection:
        print("NEO4J_DISABLED: disable SKIP_NEO4J_CONNECTION to run this check.")
        return 1
    try:
        neo4j_client.connect()
        repo = OntologyRepo(neo4j_client.driver, settings)
        repo.validate_index()
        if args.search:
            # 검색은 날짜를 사용하지 않는다. API 계약과 분리된 읽기 전용 점검 입력이다.
            event = EventInput(title=args.search, startDate="2000-01-01")
            result = OntologyRetrievalService(repository=repo).search(event, args.owner_id)
            print(result.model_dump_json(indent=2))
            return 1 if result.error_code else 0
        print("Activity vector index is ONLINE and compatible.")
        return 0
    except (BusinessException, OntologyLookupError, DriverError, Neo4jError) as exc:
        print(f"Ontology check failed: {getattr(exc, 'code', type(exc).__name__)}")
        return 1
    finally:
        neo4j_client.close()


if __name__ == "__main__":
    raise SystemExit(main())
