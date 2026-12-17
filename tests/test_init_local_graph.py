import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location('init_local_graph', Path(__file__).parents[1] / 'scripts/init_local_graph.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_split_preserves_quoted_semicolons_and_comment_markers():
    source = "// skip;\nRETURN 'a;b//c', `x;y`; /* skip; */ RETURN \"x;z\";"
    assert module.statements(source) == ["RETURN 'a;b//c', `x;y`", 'RETURN "x;z"']


def test_split_preserves_escapes_and_doubled_quotes():
    assert module.statements("RETURN 'a\\\';b'; RETURN 'a'';b';") == ["RETURN 'a\\\';b'", "RETURN 'a'';b'"]


def test_split_rejects_unfinished_source():
    with pytest.raises(ValueError):
        module.statements("RETURN 'unfinished")


def test_seed_checks_reject_missing_dependencies_and_invalid_relationships():
    module.validate_checks([{'missingSharedCodes': [], 'invalidRelationshipCount': 0}])
    with pytest.raises(RuntimeError):
        module.validate_checks([{'missingSharedCodes': ['meeting']}])
    with pytest.raises(RuntimeError):
        module.validate_checks([{'invalidRelationshipCount': 1}])


def test_index_validation_accepts_neo4j_uppercase_similarity():
    class Result:
        def consume(self):
            return None
        def __iter__(self):
            return iter([
                {'name': name, 'state': 'ONLINE', 'labelsOrTypes': [label],
                 'properties': ['embedding'],
                 'options': {'indexConfig': {'vector.dimensions': 4096, 'vector.similarity_function': 'COSINE'}}}
                for name, label in module.INDEXES.items()
            ])
    class Session:
        def run(self, *args, **kwargs):
            return Result()
    module.indexes(Session(), 4096)


def test_backfill_keeps_d102_dimension_after_common_service_migration(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from app.services.recommendation import embedding_service

    factory = Mock()
    monkeypatch.setattr(embedding_service, 'EmbeddingService', factory)
    session = Mock()
    session.run.return_value.data.return_value = []
    settings = SimpleNamespace(upstage_passage_embedding_model='solar-embedding-1-large-passage', d102_embedding_dimension=4096)
    module.embed(session, settings)
    factory.assert_called_once_with(dimension=4096)
