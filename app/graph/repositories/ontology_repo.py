from neo4j.exceptions import DriverError, Neo4jError
from pydantic import ValidationError

from app.schemas.recommendation.ontology import ActivityCandidate, RuleActionCandidate


class OntologyLookupError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class OntologyRepo:
    def __init__(self, driver, config):
        self.driver = driver
        self.config = config

    def _read(self, query, **params):
        try:
            records, _, _ = self.driver.execute_query(
                query, parameters_=params, database_=self.config.neo4j_database, routing_="r",
            )
            return records
        except (DriverError, Neo4jError):
            raise OntologyLookupError("NEO4J_UNAVAILABLE") from None

    def validate_index(self):
        rows = self._read("""
            SHOW VECTOR INDEXES YIELD name, state, entityType, labelsOrTypes, properties, options
            WHERE name = $index_name
            RETURN state, entityType, labelsOrTypes, properties, options
        """, index_name=self.config.ontology_activity_index)
        if not rows:
            raise OntologyLookupError("INDEX_MISSING")
        row = rows[0]
        if row.get("state") != "ONLINE":
            raise OntologyLookupError("INDEX_NOT_READY")
        options = row.get("options") or {}
        index_config = options.get("indexConfig", {})
        if (row.get("entityType") != "NODE" or row.get("labelsOrTypes") != ["Activity"]
                or row.get("properties") != [self.config.ontology_embedding_property]
                or index_config.get("vector.dimensions") != self.config.ontology_embedding_dimension
                or str(index_config.get("vector.similarity_function", "")).lower() != "cosine"):
            raise OntologyLookupError("INDEX_INCOMPATIBLE")

    def find_activities(self, vector):
        self.validate_index()
        window = self.config.ontology_search_top_k
        maximum = self.config.ontology_search_max_top_k
        candidates_by_id = {}
        while True:
            rows = self._read("""
                CALL db.index.vector.queryNodes($index_name, $top_k, $vector)
                YIELD node, score
                WITH collect({node: node, score: score}) AS neighbors
                RETURN size(neighbors) AS retrieved_count,
                    [item IN neighbors
                     WHERE item.node:Activity AND item.node.status = 'ACTIVE'
                       AND item.node.embeddingModel = $passage_model
                       AND item.score >= $min_score |
                     {activity_id: item.node.activityId, name: item.node.name,
                      description: item.node.description,
                      aliases: coalesce(item.node.aliases, []), score: item.score}]
                    AS candidates
            """, index_name=self.config.ontology_activity_index, top_k=window, vector=vector,
                passage_model=self.config.upstage_passage_embedding_model,
                min_score=self.config.ontology_candidate_min_score)
            try:
                row = rows[0]
                count = row['retrieved_count']
                if type(count) is not int or count < 0 or count > window:
                    raise ValueError('Invalid search count.')
                for raw in row['candidates']:
                    candidate = ActivityCandidate.model_validate(dict(raw))
                    old = candidates_by_id.get(candidate.activity_id)
                    if old is None or candidate.score > old.score:
                        candidates_by_id[candidate.activity_id] = candidate
            except (ValidationError, ValueError, TypeError, KeyError, IndexError):
                raise OntologyLookupError('INVALID_GRAPH_DATA') from None
            candidates = sorted(candidates_by_id.values(), key=lambda c: (-c.score, c.activity_id))
            if len(candidates) >= self.config.ontology_candidate_limit or count < window:
                return candidates[:self.config.ontology_candidate_limit]
            if window >= maximum:
                raise OntologyLookupError('SEARCH_WINDOW_EXHAUSTED')
            window = min(window * 2, maximum)

    def find_actions(self, activity_ids, owner_id):
        if not activity_ids:
            return []
        rows = self._read("""
            UNWIND $activity_ids AS activity_id
            CALL (activity_id) {
                MATCH (activity:Activity {activityId: activity_id})
                      <-[:APPLIES_TO]-(rule:PreparationRule)-[:SUGGESTS]->(action:Action)
                WHERE activity.status = 'ACTIVE' AND rule.status = 'APPROVED'
                  AND coalesce(rule.conditionCode, '') <> 'UNSUPPORTED'
                  AND action.status = 'ACTIVE' AND rule.ownerId = 'GLOBAL'
                WITH DISTINCT activity, rule, action
                ORDER BY coalesce(rule.importance, 0) DESC, rule.ruleId, action.actionId
                LIMIT $limit
                RETURN activity.activityId AS activity_id_result,
                       rule.ruleId AS rule_id, rule.name AS rule_name, rule.ownerId AS owner_id,
                       rule.version AS version, rule.sourceType AS source_type,
                       rule.timingRule AS timing_rule, rule.offsetDays AS offset_days, rule.conditionCode AS condition_code,
                       rule.importance AS importance,
                       action.actionId AS action_id, action.name AS action_name,
                       action.description AS description, action.messageTemplate AS message_template,
                       coalesce(action.templateSlots, []) AS template_slots
            }
            RETURN activity_id_result AS activity_id, rule_id, rule_name, owner_id,
                   version, source_type, timing_rule, offset_days, condition_code, importance,
                   action_id, action_name, description, message_template, template_slots
            ORDER BY activity_id, coalesce(importance, 0) DESC, rule_id, action_id
        """, activity_ids=list(dict.fromkeys(activity_ids)),
            limit=self.config.ontology_actions_per_activity)
        try:
            candidates = [RuleActionCandidate.model_validate(dict(row)) for row in rows]
        except ValidationError:
            raise OntologyLookupError("INVALID_GRAPH_DATA") from None
        if any(c.owner_id != "GLOBAL" or c.activity_id not in activity_ids for c in candidates):
            raise OntologyLookupError("INVALID_GRAPH_DATA")
        return candidates
