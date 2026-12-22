from dataclasses import dataclass
import hashlib
import json
import unicodedata
from neo4j.exceptions import DriverError, Neo4jError

REQUIRED_CONSTRAINTS = {
    'Activity': 'activityId', 'Action': 'actionId',
    'PreparationRule': 'ruleId', 'RecommendationProposalBatch': 'requestKey',
}


@dataclass(frozen=True)
class StorageResult:
    outcome: str
    created: int = 0
    duplicates: int = 0


class KnowledgeWriteError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def normalized_name(value):
    return ' '.join(unicodedata.normalize('NFKC', value).casefold().split())


class KnowledgeRepo:
    def __init__(self, driver, config):
        self.driver, self.config = driver, config

    def check_constraints(self):
        rows, _, _ = self.driver.execute_query(
            'SHOW CONSTRAINTS YIELD type, labelsOrTypes, properties RETURN type, labelsOrTypes, properties',
            database_=self.config.neo4j_database, routing_='r')
        found = {(r['labelsOrTypes'][0], r['properties'][0]) for r in rows
                 if r['type'] in ('UNIQUENESS', 'NODE_PROPERTY_UNIQUENESS', 'NODE_KEY')
                 and len(r['labelsOrTypes']) == len(r['properties']) == 1}
        if not set(REQUIRED_CONSTRAINTS.items()).issubset(found):
            raise KnowledgeWriteError('KNOWLEDGE_SCHEMA_NOT_READY')

    def store(self, request, plan):
        try:
            self.check_constraints()
            with self.driver.session(database=self.config.neo4j_database) as session:
                return session.execute_write(self.store_transaction, request, plan)
        except (DriverError, Neo4jError):
            raise KnowledgeWriteError('KNOWLEDGE_STORE_UNAVAILABLE') from None

    @staticmethod
    def store_transaction(tx, request, plan):
        key = digest([request.owner_id, request.request_id])
        fingerprint = digest(request.model_dump(mode='json', exclude={'request_id'}))
        batch = tx.run('''
            MERGE (batch:RecommendationProposalBatch {requestKey: $key})
            ON CREATE SET batch.inputHash = $fingerprint, batch.state = 'OPEN', batch.createdAt = datetime()
            SET batch.lockVersion = coalesce(batch.lockVersion, 0) + 1
            RETURN batch.inputHash AS inputHash, batch.state AS state
        ''', key=key, fingerprint=fingerprint).single()
        if batch['inputHash'] != fingerprint:
            raise KnowledgeWriteError('KNOWLEDGE_REQUEST_CONFLICT')
        if batch['state'] == 'COMMITTED':
            return StorageResult('ALREADY_STORED')
        created = 0
        for entry in plan:
            activity_id = KnowledgeRepo.resolve_node(tx, 'Activity', 'activityId', entry['activity'])
            action_id = KnowledgeRepo.resolve_node(tx, 'Action', 'actionId', entry['action'])
            rule = entry['rule']
            duplicates = list(tx.run('''
                MATCH (a:Activity {activityId: $activity})<-[:APPLIES_TO]-(r:PreparationRule)
                      -[:SUGGESTS]->(:Action {actionId: $action})
                WHERE r.ownerId = 'GLOBAL' AND r.timingRule = $timing
                  AND r.offsetDays = $offset
                  AND coalesce(r.conditionCode, '') = coalesce($condition, '')
                RETURN DISTINCT r.status AS status
            ''', activity=activity_id, action=action_id,
                timing=rule['timing_rule'], offset=rule['offset_days'], condition=rule['condition_code']))
            if duplicates:
                if not any(r['status'] in ('PENDING', 'APPROVED') for r in duplicates):
                    raise KnowledgeWriteError('KNOWLEDGE_CONFLICT')
                continue
            rule_id = 'proposal_rule_' + digest(['GLOBAL', activity_id, action_id,
                rule['timing_rule'], rule['offset_days'], rule['condition_code']])
            result = tx.run('''
                MATCH (activity:Activity {activityId: $activity_id}), (action:Action {actionId: $action_id})
                MERGE (rule:PreparationRule {ruleId: $rule_id})
                ON CREATE SET rule.name = $name, rule.status = 'PENDING', rule.ownerId = $owner,
                    rule.version = 1, rule.sourceType = 'LLM_PROPOSED',
                    rule.timingRule = $timing, rule.offsetDays = $offset, rule.conditionCode = $condition,
                    rule.createdAt = datetime(), rule.proposalKey = $rule_id
                RETURN rule.status AS status, rule.ownerId AS owner,
                    rule.timingRule AS timing, rule.offsetDays AS offset, rule.conditionCode AS condition
            ''', activity_id=activity_id, action_id=action_id, rule_id=rule_id, owner='GLOBAL',
                name=rule['name'], timing=rule['timing_rule'], offset=rule['offset_days'], condition=rule['condition_code'])
            row = result.single()
            created += result.consume().counters.nodes_created
            if not row or row['status'] not in ('PENDING', 'APPROVED') or row['owner'] != 'GLOBAL':
                raise KnowledgeWriteError('KNOWLEDGE_CONFLICT')
            if (row['timing'], row['offset'], row['condition']) != (rule['timing_rule'], rule['offset_days'], rule['condition_code']):
                raise KnowledgeWriteError('KNOWLEDGE_CONFLICT')
            links = tx.run('''
                MATCH (rule:PreparationRule {ruleId: $rule})
                OPTIONAL MATCH (rule)-[:APPLIES_TO]->(a:Activity)
                OPTIONAL MATCH (rule)-[:SUGGESTS]->(b:Action)
                RETURN collect(DISTINCT a.activityId) AS activities, collect(DISTINCT b.actionId) AS actions
            ''', rule=rule_id).single()
            if (any(id != activity_id for id in links['activities']) or
                    any(id != action_id for id in links['actions'])):
                raise KnowledgeWriteError('KNOWLEDGE_CONFLICT')
            if row['status'] == 'APPROVED':
                if not links['activities'] or not links['actions']:
                    raise KnowledgeWriteError('KNOWLEDGE_CONFLICT')
                continue
            tx.run('''
                MATCH (activity:Activity {activityId: $activity}), (action:Action {actionId: $action}),
                      (rule:PreparationRule {ruleId: $rule})
                MERGE (rule)-[:APPLIES_TO]->(activity)
                MERGE (rule)-[:SUGGESTS]->(action)
            ''', activity=activity_id, action=action_id, rule=rule_id).consume()
        tx.run('''MATCH (batch:RecommendationProposalBatch {requestKey: $key})
                  SET batch.state = 'COMMITTED', batch.completedAt = datetime()''', key=key).consume()
        return StorageResult('STORED' if created else 'DUPLICATE', created, len(plan) - created)

    @staticmethod
    def resolve_node(tx, label, id_property, choice):
        # label/id_property는 이 모듈의 고정 상수이며 LLM 문자열을 쿼리에 삽입하지 않는다.
        existing_id = choice.get('activity_id') if label == 'Activity' else choice.get('action_id')
        if existing_id is not None:
            row = tx.run(f'MATCH (n:{label} {{{id_property}: $id}}) RETURN n.status AS status', id=existing_id).single()
            if not row or row['status'] != 'ACTIVE':
                raise KnowledgeWriteError('KNOWLEDGE_STALE_REFERENCE')
            return existing_id
        name_key = normalized_name(choice['name'])
        # 수동 등록 노드는 ID가 달라도 동일 이름이면 재사용한다. 의미 유사성 병합은 수동 승인 단계다.
        candidates = tx.run(f'''MATCH (n:{label})
            WHERE n.canonicalName = $name OR n.canonicalName IS NULL
            RETURN n.{id_property} AS id, n.status AS status,
                   n.canonicalName AS canonical, n.name AS name''', name=name_key)
        # Legacy names must use exactly the same Unicode/case/whitespace rules.
        # Read-only fallback: never merge ambiguous legacy nodes automatically.
        rows = [row for row in candidates if row['canonical'] == name_key or
                (isinstance(row['name'], str) and normalized_name(row['name']) == name_key)]
        if rows:
            if len(rows) != 1 or not rows[0]['id'] or rows[0]['status'] not in ('ACTIVE', 'PENDING'):
                raise KnowledgeWriteError('KNOWLEDGE_AMBIGUOUS_DUPLICATE')
            return rows[0]['id']
        node_id = 'proposal_' + label.lower() + '_' + digest(name_key)
        extras = ', n.messageTemplate = $name, n.templateSlots = []' if label == 'Action' else ', n.aliases = []'
        row = tx.run(f'''
            MERGE (n:{label} {{{id_property}: $id}})
            ON CREATE SET n.name = $name, n.description = $description, n.canonicalName = $canonical,
                          n.status = 'PENDING', n.ownerId = 'GLOBAL', n.sourceType = 'LLM_PROPOSED', n.createdAt = datetime(){extras}
            RETURN n.status AS status
        ''', id=node_id, name=choice['name'], description=choice['description'], canonical=name_key).single()
        if row['status'] not in ('ACTIVE', 'PENDING'):
            raise KnowledgeWriteError('KNOWLEDGE_CONFLICT')
        return node_id
