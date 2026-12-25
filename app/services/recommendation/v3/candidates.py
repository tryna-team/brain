import unicodedata


def matched_activities(retrieval):
    if retrieval.mapping_status != 'MATCHED' or retrieval.lookup_status == 'ERROR':
        return {}
    return {a.activity_id: a for a in retrieval.activities
            if a.activity_id == retrieval.selected_activity_id}


def candidate_map(retrieval):
    if retrieval.mapping_status != 'MATCHED' or retrieval.lookup_status != 'FOUND':
        return {}
    selected = retrieval.selected_activity_id
    if selected not in matched_activities(retrieval):
        return {}
    return {f'c{index + 1}': row for index, row in enumerate(retrieval.actions)
            if row.activity_id == selected and row.condition_code != 'UNSUPPORTED'}


def matches_action_title(title, action_name):
    def normalize(value):
        return ''.join(unicodedata.normalize('NFKC', value).split())
    return isinstance(title, str) and normalize(title) == normalize(action_name)
