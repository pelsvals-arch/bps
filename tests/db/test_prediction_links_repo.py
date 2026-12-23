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


def test_linked_result_actuals_returns_settled_labels(tmp_path):
    repo = _repo(tmp_path)
    with repo.connection() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO prediction_result_links "
            "(prediction_event_uid, result_event_uid, confidence) VALUES (?,?,?)",
            ("prediction-a", "espn:1", 1.0),
        )
        conn.execute(
            """
            INSERT INTO predictions(
                prediction_id, event_uid, market, outcome, model_prob, observed_at,
                actual_outcome
            ) VALUES ('row-a', 'prediction-a', 'match_winner', 'p1', 0.6, ?, 1)
            """,
            ("2026-01-01T10:00:00+00:00",),
        )
        conn.execute(
            "INSERT INTO results(event_uid, participant_a, participant_b, score, event_date) "
            "VALUES ('espn:1', 'A', 'B', '6-4 6-4', '2026-01-01')"
        )
    assert repo.linked_result_actuals() == {"prediction-a": {"actual": 1, "score": "6-4 6-4"}}


def test_linked_result_rows_maps_prediction_uid_to_result_row(tmp_path):
    repo = _repo(tmp_path)
    with repo.connection() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO prediction_result_links "
            "(prediction_event_uid, result_event_uid, confidence) VALUES (?,?,?)",
            ("prediction-a", "espn:1", 1.0),
        )
        conn.execute(
            "INSERT INTO results(event_uid, participant_a, participant_b, score, event_date) "
            "VALUES ('espn:1', 'A', 'B', '6-4 6-4', '2026-01-01')"
        )
    rows = repo.linked_result_rows()
    assert set(rows) == {"prediction-a"}
    assert rows["prediction-a"]["result_uid"] == "espn:1"
    assert rows["prediction-a"]["score"] == "6-4 6-4"


def test_linked_result_rows_is_empty_without_links(tmp_path):
    assert _repo(tmp_path).linked_result_rows() == {}


def test_linked_result_actuals_skips_conflicting_labels(tmp_path):
    repo = _repo(tmp_path)
    with repo.connection() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO prediction_result_links "
            "(prediction_event_uid, result_event_uid, confidence) VALUES (?,?,?)",
            ("prediction-a", "espn:1", 1.0),
        )
        for prediction_id, actual in (("row-a", 1), ("row-b", 0)):
            conn.execute(
                """
                INSERT INTO predictions(
                    prediction_id, event_uid, market, outcome, model_prob, observed_at,
                    actual_outcome
                ) VALUES (?, 'prediction-a', 'match_winner', 'p1', 0.6, ?, ?)
                """,
                (prediction_id, "2026-01-01T10:00:00+00:00", actual),
            )
    assert repo.linked_result_actuals() == {}
