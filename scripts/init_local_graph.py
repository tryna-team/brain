"""로컬 Neo4j seed, passage embedding, vector index 초기화.

컨테이너의 /graph-db를 읽는다. 운영 DB와 로컬 이외의 주소는 허용하지 않는다.
"""
from __future__ import annotations

import argparse
import hashlib
import math
import time
from pathlib import Path
from urllib.parse import urlparse

SEEDS = (
    'teamProject/tryna_team_project_knowledge_base_v0.5.cypher',
    'travel/tryna_travel_knowledge_base_v0.1.cypher',
    'hangout/tryna_hangout_knowledge_base_v0.1.cypher',
    'academic/tryna_academic_knowledge_base_v0.1.cypher',
    'workCareer/tryna_work_career_knowledge_base_v0.1.cypher',
    'socialOccasion/tryna_social_occasion_knowledge_base_v0.1.cypher',
)
INDEXES = {
    'event_type_embedding_idx': 'EventType',
    'context_embedding_idx': 'Context',
    'place_type_embedding_idx': 'PlaceType',
    'recommendation_embedding_idx': 'RecommendationTemplate',
}


def statements(source: str) -> list[str]:
    """문자열/백틱/주석 안의 세미콜론을 보존해 Cypher를 분리한다."""
    result, buf = [], []
    quote = None
    line_comment = block_comment = False
    i = 0
    while i < len(source):
        ch = source[i]
        pair = source[i:i + 2]
        if line_comment:
            if ch == '\n':
                line_comment = False
                buf.append('\n')
        elif block_comment:
            if pair == '*/':
                block_comment = False
                buf.append(' ')
                i += 1
        elif quote:
            buf.append(ch)
            if ch == '\\' and i + 1 < len(source):
                i += 1
                buf.append(source[i])
            elif ch == quote:
                if i + 1 < len(source) and source[i + 1] == quote:
                    i += 1
                    buf.append(source[i])
                else:
                    quote = None
        elif pair == '//':
            line_comment = True
            i += 1
        elif pair == '/*':
            block_comment = True
            i += 1
        elif ch in "'\"`":
            quote = ch
            buf.append(ch)
        elif ch == ';':
            if ''.join(buf).strip():
                result.append(''.join(buf).strip())
            buf = []
        else:
            buf.append(ch)
        i += 1
    if quote or block_comment:
        raise ValueError('종료되지 않은 Cypher 문자열 또는 주석')
    if ''.join(buf).strip():
        result.append(''.join(buf).strip())
    return result


def validate_checks(rows):
    for row in rows:
        for key, value in row.items():
            if key.lower().startswith('missing') and value:
                raise RuntimeError(f'Seed 선행 데이터 누락: {key}={value}')
            if key.lower().startswith('invalid') and value:
                raise RuntimeError(f'Seed 검증 실패: {key}={value}')


def seed(session, root):
    # 모든 파일/구문을 쓰기 전에 확인한다.
    sources = [(name, (root / name).read_text(encoding='utf-8')) for name in SEEDS]
    parsed = [(name, hashlib.sha256(s.encode()).hexdigest(), statements(s)) for name, s in sources]
    for name, digest, _ in parsed:
        old = session.run('MATCH (m:_LocalSeedMigration {name:$name}) RETURN m.sha256 AS sha', name=name).single()
        if old and old['sha'] != digest:
            raise RuntimeError(f'{name}: 기존 seed 변경 감지. 데이터 보존을 위해 자동 재적용하지 않습니다. 별도 migration이 필요합니다.')
    for name, digest, queries in parsed:
        if session.run('MATCH (m:_LocalSeedMigration {name:$name}) RETURN m', name=name).single():
            print(f'seed unchanged: {name}', flush=True)
            continue
        for query in queries:
            validate_checks([r.data() for r in session.run(query)])
        session.run('MERGE (m:_LocalSeedMigration {name:$name}) SET m.sha256=$sha, m.appliedAt=datetime()', name=name, sha=digest).consume()
        print(f'seed applied: {name} ({len(queries)} statements)', flush=True)


def embed(session, settings):
    from app.services.recommendation.embedding_service import EmbeddingService
    from app.core.upstage_key_pool import upstage_key_pool
    model = settings.upstage_passage_embedding_model
    dim = settings.d102_embedding_dimension
    rows = session.run('''
        MATCH (n) WHERE any(label IN labels(n) WHERE label IN $labels)
          AND n.isActive = true AND n.embeddingText IS NOT NULL
          AND (n.embedding IS NULL OR size(n.embedding) <> $dim
            OR n.embeddingSourceText IS NULL OR n.embeddingSourceText <> n.embeddingText
            OR n.embeddingModel IS NULL OR n.embeddingModel <> $model
            OR n.embeddingProfile IS NULL OR n.embeddingProfile <> 'passage')
        RETURN elementId(n) AS id, n.code AS code, n.embeddingText AS text
        ORDER BY code
    ''', labels=list(INDEXES.values()), dim=dim, model=model).data()
    print(f'embedding pending: {len(rows)}', flush=True)
    if rows and not upstage_key_pool.is_configured:
        raise RuntimeError('UPSTAGE_API_KEY가 필요합니다. 로컬 .env.local에 설정하세요.')
    service = EmbeddingService(dimension=dim)
    for row in rows:
        vector = service.embed_passage(row['text'])
        if len(vector) != dim or not all(math.isfinite(x) for x in vector):
            raise RuntimeError('임베딩 차원/값 검증 실패')
        saved = session.run('''
            MATCH (n) WHERE elementId(n)=$id AND n.embeddingText=$text AND n.isActive=true
            SET n.embedding=$vector, n.embeddingModel=$model, n.embeddingProfile='passage',
                n.embeddingSourceText=$text, n.embeddingUpdatedAt=datetime()
            RETURN n.code AS code
        ''', id=row['id'], text=row['text'], vector=vector, model=model).single()
        if not saved:
            raise RuntimeError('임베딩 생성 중 원본 노드 변경 감지')
        print(f'embedding saved: {row["code"]}', flush=True)
        time.sleep(0.5)


def indexes(session, dimension):
    for name, label in INDEXES.items():
        session.run(f'''CREATE VECTOR INDEX {name} IF NOT EXISTS
            FOR (n:{label}) ON n.embedding OPTIONS {{indexConfig: {{
            `vector.dimensions`: $dim, `vector.similarity_function`: 'cosine'}}}}''', dim=dimension).consume()
    session.run('CALL db.awaitIndexes(120)').consume()
    found = {r['name']: r for r in session.run('SHOW VECTOR INDEXES YIELD name, state, labelsOrTypes, properties, options RETURN *')}
    for name, label in INDEXES.items():
        row = found[name]
        config = row['options']['indexConfig']
        if (row['state'] != 'ONLINE' or row['labelsOrTypes'] != [label]
                or row['properties'] != ['embedding']
                or config.get('vector.dimensions') != dimension
                or str(config.get('vector.similarity_function', '')).lower() != 'cosine'):
            raise RuntimeError(f'기존 인덱스 설정 불일치: {name}; 자동 삭제하지 않습니다.')
        print(f'index ONLINE: {name} ({dimension})', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--graph-root', type=Path, default=Path('/graph-db'))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--seed-only', action='store_true')
    mode.add_argument('--indexes-only', action='store_true')
    args = parser.parse_args()
    from app.core.config import settings
    from neo4j import GraphDatabase
    if not settings.is_local or urlparse(settings.neo4j_uri or '').hostname not in {'neo4j', 'localhost', '127.0.0.1'}:
        raise RuntimeError('로컬 Neo4j에서만 실행할 수 있습니다.')
    with GraphDatabase.driver(settings.neo4j_uri, auth=(settings.neo4j_username, settings.neo4j_password)) as driver:
        driver.verify_connectivity()
        with driver.session(database=settings.neo4j_database or 'neo4j') as session:
            if not args.indexes_only:
                seed(session, args.graph_root)
            if not args.seed_only:
                if not args.indexes_only:
                    embed(session, settings)
                indexes(session, settings.d102_embedding_dimension)
            counts = session.run('MATCH (n) WHERE any(l IN labels(n) WHERE l IN $labels) RETURN labels(n)[0] AS label, count(*) AS count ORDER BY label', labels=list(INDEXES.values())).data()
            print(f'graph counts: {counts}', flush=True)


if __name__ == '__main__':
    main()
