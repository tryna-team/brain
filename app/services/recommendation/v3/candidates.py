def candidate_map(retrieval):
    if retrieval.mapping_status == 'ERROR' or retrieval.lookup_status == 'ERROR':
        return {}
    activities = {a.activity_id for a in retrieval.activities}
    return {f'c{index + 1}': row for index, row in enumerate(retrieval.actions)
            if row.activity_id in activities}
