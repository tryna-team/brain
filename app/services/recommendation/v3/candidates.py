"""Only a confidently mapped activity may back an existing recommendation."""
import unicodedata


def candidate_map(retrieval):
    if retrieval.mapping_status != 'MATCHED' or retrieval.lookup_status != 'FOUND':
        return {}
    selected = retrieval.selected_activity_id
    if selected is None or selected not in {a.activity_id for a in retrieval.activities}:
        return {}
    return {f'c{index + 1}': row for index, row in enumerate(retrieval.actions)
            if row.activity_id == selected}


def matches_action_title(title, action_name):
    def normalize(value):
        return ''.join(unicodedata.normalize('NFKC', value).split())
    return isinstance(title, str) and normalize(title) == normalize(action_name)
