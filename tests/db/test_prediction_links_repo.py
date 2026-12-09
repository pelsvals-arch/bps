from betdash.db.repository import Repository, init_db


def _repo(tmp_path) -> Repository:
    db = tmp_path / "links.db"
    init_db(str(db))
    return Repository(str(db))


def test_linked_prediction_event_uids_returns_linked_uids(tmp_path):
    repo = _repo(tmp_path)
    with repo.connection() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO prediction_result_links "
            "(prediction_event_uid, result_event_uid, confidence) VALUES (?,?,?)",
            ("prediction-a", "espn:1", 1.0),
        )
        conn.execute(
            "INSERT OR REPLACE INTO prediction_result_links "
            "(prediction_event_uid, result_event_uid, confidence) VALUES (?,?,?)",
            ("prediction-b", "espn:2", 1.0),
        )
    assert repo.linked_prediction_event_uids() == {"prediction-a", "prediction-b"}


def test_linked_prediction_event_uids_is_empty_without_links(tmp_path):
    assert _repo(tmp_path).linked_prediction_event_uids() == set()
