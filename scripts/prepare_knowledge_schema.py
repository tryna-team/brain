import argparse
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.core.config import settings
from app.graph.neo4j_client import neo4j_client
from app.graph.repositories.knowledge_repo import KnowledgeRepo, REQUIRED_CONSTRAINTS


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    try:
        neo4j_client.connect()
        driver = neo4j_client.driver
        if args.apply:
            for label, prop in REQUIRED_CONSTRAINTS.items():
                name = 'knowledge_' + label.lower() + '_unique'
                driver.execute_query(f'CREATE CONSTRAINT {name} IF NOT EXISTS FOR (n:{label}) REQUIRE n.{prop} IS UNIQUE',
                                     database_=settings.neo4j_database)
        KnowledgeRepo(driver, settings).check_constraints()
        print('Knowledge storage constraints are ready.')
        return 0
    except Exception as exc:
        print(f'Knowledge schema check failed: {getattr(exc, "code", type(exc).__name__)}')
        return 1
    finally:
        neo4j_client.close()


if __name__ == '__main__':
    raise SystemExit(main())
