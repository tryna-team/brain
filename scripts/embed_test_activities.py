"""지정된 회의·약속 테스트 Activity의 벡터만 생성한다. 기본은 조회, --apply로 저장."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings
from app.graph.neo4j_client import neo4j_client
from app.graph.repositories.ontology_repo import OntologyRepo
from app.services.recommendation.ontology_retrieval_service import activity_embedding_text
from app.services.recommendation.embedding_service import EmbeddingService

DATASET = "recommendation_meeting_v1"
IDS = ["test_activity_meeting", "test_activity_social_meeting"]


def save(tx, rows, model, embedding_property="embedding"):
    count = tx.run("""
        UNWIND $rows AS row
        MATCH (a:Activity {activityId: row.id})
        WHERE a.isTestData = true AND a.testDataset = $dataset
          AND a.status = 'ACTIVE' AND a[$embedding_property] IS NULL
          AND a.name = row.name
          AND coalesce(a.description, '') = row.description
          AND coalesce(a.aliases, []) = row.aliases
        SET a += row.vector_properties, a.embeddingModel = $model,
            a.embeddingUpdatedAt = datetime()
        RETURN count(a) AS updated
    """, rows=[{**row, "vector_properties": {embedding_property: row["vector"]}} for row in rows],
        dataset=DATASET, model=model, embedding_property=embedding_property).single()["updated"]
    if count != len(rows):
        raise ValueError("Targets changed during embedding; transaction rolled back.")
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        neo4j_client.connect()
        driver = neo4j_client.driver
        OntologyRepo(driver, settings).validate_index()
        records, _, _ = driver.execute_query("""
            MATCH (a:Activity)
            WHERE a.activityId IN $ids AND a.isTestData = true
              AND a.testDataset = $dataset AND a.status = 'ACTIVE'
            RETURN a.activityId AS id, a.name AS name,
                   coalesce(a.description, '') AS description,
                   coalesce(a.aliases, []) AS aliases,
                   a[$embedding_property] IS NOT NULL AS hasEmbedding,
                   size(a[$embedding_property]) AS dimensions, a.embeddingModel AS model
            ORDER BY id
        """, ids=IDS, dataset=DATASET, embedding_property=settings.ontology_embedding_property,
            database_=settings.neo4j_database, routing_="r")
        targets = [dict(r) for r in records]
        if len(targets) != 2 or {r['id'] for r in targets} != set(IDS):
            raise ValueError("Expected exactly two distinct ACTIVE test activities.")
        print(json.dumps({"passageModel": settings.upstage_passage_embedding_model,
                          "targets": targets}, ensure_ascii=False, indent=2), flush=True)
        if not args.apply:
            return 0
        embedder = EmbeddingService(dimension=settings.ontology_embedding_dimension)
        rows = []
        for target in targets:
            if target['hasEmbedding']:
                if target['dimensions'] != settings.ontology_embedding_dimension or target['model'] != embedder.passage_model:
                    raise ValueError("Existing embedding is incompatible; refusing to overwrite.")
                continue
            vector = embedder.embed_passage(activity_embedding_text(target['name'], target['description'], target['aliases']))
            if not any(vector):
                raise ValueError("Embedding is a zero vector.")
            rows.append({**target, "vector": vector})
        if rows:
            with driver.session(database=settings.neo4j_database) as session:
                count = session.execute_write(save, rows, embedder.passage_model, settings.ontology_embedding_property)
            print(f"Saved embeddings for {count} test activities.")
        else:
            print("Both test activities already have compatible embeddings; no writes.")
        return 0
    except Exception as exc:
        # 연결 문자열·인증 정보가 포함될 수 있는 예외 원문은 출력하지 않는다.
        print(f"Test embedding failed: {type(exc).__name__}", file=sys.stderr)
        cause = exc.__cause__
        print(f"Cause: {type(cause).__name__ if cause else 'none'}", file=sys.stderr)
        response = getattr(cause, "response", None)
        if response is not None:
            from app.services.recommendation.v3.error_diagnostics import provider_error_details
            auth = response.request.headers.get("Authorization", "") if response.request else ""
            print(json.dumps(provider_error_details(response, api_key=auth.removeprefix("Bearer "), messages=[])), file=sys.stderr)
        return 1
    finally:
        neo4j_client.close()


if __name__ == "__main__":
    raise SystemExit(main())
