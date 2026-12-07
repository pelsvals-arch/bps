from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _load():
    path = ROOT / "scripts" / "har_summary.py"
    spec = importlib.util.spec_from_file_location("har_summary_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_entry_rows_redacts_sensitive_headers_and_extracts_shape() -> None:
    mod = _load()
    har = {
        "log": {
            "entries": [
                {
                    "request": {
                        "method": "GET",
                        "url": "https://line.example.com/events/list?lang=ru&scopeMarket=1600",
                        "headers": [
                            {"name": "Cookie", "value": "secret-cookie"},
                            {"name": "Authorization", "value": "Bearer secret"},
                            {"name": "Accept", "value": "application/json"},
                            {"name": "X-Pan-Source", "value": "REDESIGN_WEB"},
                        ],
                        "queryString": [{"name": "lang", "value": "ru"}],
                    },
                    "response": {
                        "status": 200,
                        "content": {
                            "mimeType": "application/json",
                            "text": json.dumps(
                                {
                                    "events": [{"id": 1, "team1": "A", "team2": "B"}],
                                    "customFactors": {"1": [{"f": 921, "v": 2.1}]},
                                }
                            ),
                        },
                    },
                    "time": 12,
                }
            ]
        }
    }

    rows = mod._entry_rows(har)

    assert len(rows) == 1
    row = rows[0]
    assert row["path"] == "/events/list"
    assert row["query"] == {"lang": "ru"}
    assert row["request_headers"]["Cookie"] == "<redacted>"
    assert row["request_headers"]["Authorization"] == "<redacted>"
    assert row["request_headers"]["Accept"] == "application/json"
    assert row["request_headers"]["X-Pan-Source"] == "REDESIGN_WEB"
    assert row["json_shape"]["events"][0]["team1"] == "A"
    assert row["interesting"] is True


def test_looks_interesting_matches_bookmaker_hints() -> None:
    mod = _load()
    assert mod._looks_interesting("https://host/events/list", "application/json")
    assert mod._looks_interesting("wss://feed/ws", "")
    assert not mod._looks_interesting("https://host/static/logo.png", "image/png")
