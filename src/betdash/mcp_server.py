"""Read-only MCP server exposing BetDash research data to local agents.

This is intentionally local/read-only: no bet placement, no collector control,
no external paid APIs. It surfaces data already stored in the local SQLite DB.
"""

from __future__ import annotations

import json
from datetime import UTC
from typing import Any

from betdash.config import Settings
from betdash.db.repository import Repository


def _repo(settings: Settings | None = None) -> Repository:
    settings = settings or Settings()
    return Repository(settings.db_path, init=False)


def _json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, default=str)


def status_payload(settings: Settings | None = None) -> dict[str, Any]:
    settings = settings or Settings()
    repo = Repository(settings.db_path, init=False)
    payload = repo.status()
    payload["db_path"] = settings.db_path
    return payload


def adapter_health_payload(settings: Settings | None = None) -> list[dict[str, Any]]:
    repo = _repo(settings)
    with repo.connection(ensure_schema=False, read_only=True) as conn:
        rows = conn.execute(
            """
            SELECT bookmaker, status, last_success, error_count, adapter_version,
                   last_error, rows_last_poll, payload_hash, freshness_sec,
                   rows_parsed, rows_dropped, parse_errors
            FROM adapter_health
            ORDER BY bookmaker
            """
        ).fetchall()
    return [dict(row) for row in rows]


def signals_payload(
    limit: int = 20, min_edge: float = 0.03, settings: Settings | None = None
) -> list[dict[str, Any]]:
    # Read-only copy of signal selection logic to avoid mutating schema/DB.
    repo = _repo(settings)
    limit = max(1, min(int(limit), 200))
    min_edge = float(min_edge)
    with repo.connection(ensure_schema=False, read_only=True) as conn:
        rows = conn.execute(
            """
            SELECT p.prediction_id, p.event_uid, p.market, p.line, p.outcome,
                   p.model_prob, p.raw_model_prob, p.market_prob, p.market_coverage,
                   p.market_observed_at, p.odds_decimal, p.clv, p.observed_at
            FROM predictions p
            WHERE p.odds_decimal IS NOT NULL
              AND p.model_prob > 0
            ORDER BY p.observed_at DESC, p.model_prob DESC
            LIMIT 2000
            """
        ).fetchall()
    # Reuse the same edge calculation by delegating to list_signals-like logic.
    # Import locally to keep module import light.
    from datetime import datetime

    from betdash.analytics.edge import model_edge

    def observed_dt(row: Any) -> datetime | None:
        raw = row["market_observed_at"] or row["observed_at"]
        try:
            return datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        except ValueError:
            return None

    seen: set[tuple] = set()
    out: list[dict[str, Any]] = []
    now = datetime.now(UTC)
    for r in rows:
        key = (r["event_uid"], r["market"], r["line"], r["outcome"])
        if key in seen:
            continue
        seen.add(key)
        odds = float(r["odds_decimal"])
        if odds <= 1.0:
            continue
        implied = 1.0 / odds
        raw_prob = r["raw_model_prob"]
        model_p = float(r["model_prob"])
        if raw_prob is not None and r["market_prob"] is not None:
            result = model_edge(
                float(raw_prob),
                implied,
                float(r["market_prob"]),
                int(r["market_coverage"] or 0),
                observed_dt(r),
                now=now,
            )
            edge = result.model_edge
            if result.status != "ok" or edge is None:
                continue
            status, market_prob, coverage, freshness = (
                result.status,
                result.market_prob,
                result.coverage,
                result.freshness_sec,
            )
            display_model = float(raw_prob)
        else:
            edge = model_p - implied
            status, market_prob, coverage, freshness = "legacy_implied", implied, None, None
            display_model = model_p
        if edge >= min_edge:
            out.append(
                {
                    "prediction_id": r["prediction_id"],
                    "event": r["event_uid"],
                    "market": r["market"],
                    "line": r["line"],
                    "outcome": r["outcome"],
                    "model_p": round(display_model, 4),
                    "market_implied": round(implied, 4),
                    "edge_pct": round(edge * 100, 2),
                    "odds": odds,
                    "clv": r["clv"],
                    "edge_status": status,
                    "model_prob": display_model,
                    "market_prob": market_prob,
                    "market_coverage": coverage,
                    "freshness_sec": freshness,
                }
            )
        if len(out) >= limit:
            break
    return out


def predictions_payload(
    limit: int = 50, model_run_id: str | None = None, settings: Settings | None = None
) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit), 500))
    repo = _repo(settings)
    with repo.connection(ensure_schema=False, read_only=True) as conn:
        query = """
            SELECT model_run_id, event_uid, market, outcome, line, model_prob, odds_decimal,
                   bookmaker, observed_at, event_start_at, created_at, reasons_json
            FROM predictions
        """
        params: list[Any] = []
        if model_run_id is not None:
            query += " WHERE model_run_id = ?"
            params.append(model_run_id)
        query += " ORDER BY created_at DESC, id DESC LIMIT ?"
        params.append(limit)
        rows = conn.execute(query, params).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        raw = item.pop("reasons_json", None)
        reasons: list[str] = []
        if isinstance(raw, str) and raw.strip():
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    reasons = [str(x) for x in parsed if str(x).strip()]
            except Exception:
                reasons = []
        item["reasons"] = reasons
        out.append(item)
    return out


def latest_snapshots_payload(
    event_uid: str, settings: Settings | None = None
) -> list[dict[str, Any]]:
    repo = _repo(settings)
    with repo.connection(ensure_schema=False, read_only=True) as conn:
        rows = conn.execute(
            """
            SELECT event_uid, bookmaker, market, outcome, line, odds_decimal, observed_at,
                   source_event_id, is_live, correction_type
            FROM (
                SELECT *, ROW_NUMBER() OVER (
                    PARTITION BY bookmaker, market, outcome, line_key
                    ORDER BY observed_at DESC, id DESC
                ) AS rn
                FROM odds_snapshots WHERE event_uid = ?
            ) WHERE rn = 1
            ORDER BY bookmaker, market, outcome, line
            """,
            (event_uid,),
        ).fetchall()
    return [dict(row) for row in rows]


def events_payload(
    query: str = "", limit: int = 50, settings: Settings | None = None
) -> list[dict[str, Any]]:
    """Search canonical events by participant name/uid/league (read-only)."""
    q = (query or "").strip().lower()
    limit = max(1, min(int(limit), 200))
    repo = _repo(settings)
    sql = """
        SELECT event_uid, sport, league, participant_ids, start_at, mapping_confidence
        FROM canonical_events
        WHERE (? = '' OR lower(event_uid) LIKE ? OR lower(league) LIKE ? OR lower(participant_ids) LIKE ?)
        ORDER BY start_at DESC
        LIMIT ?
    """
    like = f"%{q}%"
    with repo.connection(ensure_schema=False, read_only=True) as conn:
        rows = conn.execute(sql, (q, like, like, like, limit)).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        out.append(
            {
                "event_uid": row["event_uid"],
                "sport": row["sport"],
                "league": row["league"],
                "participant_ids": json.loads(row["participant_ids"]),
                "start_at": row["start_at"],
                "mapping_confidence": row["mapping_confidence"],
            }
        )
    return out


def open_positions_payload(settings: Settings | None = None) -> list[dict[str, Any]]:
    repo = _repo(settings)
    with repo.connection(ensure_schema=False, read_only=True) as conn:
        rows = conn.execute(
            "SELECT * FROM bets WHERE settled_at IS NULL ORDER BY placed_at DESC"
        ).fetchall()
    return [dict(r) for r in rows]


def report_payload(settings: Settings | None = None) -> dict[str, Any]:
    repo = _repo(settings)
    with repo.connection(ensure_schema=False, read_only=True) as conn:
        rows = conn.execute("SELECT * FROM bets WHERE settled_at IS NOT NULL").fetchall()
    bets = [dict(r) for r in rows]
    settled = bets
    pnl = sum(float(b.get("pnl") or 0.0) for b in settled)
    wins = [b for b in settled if b.get("result") == 1]
    losses = [b for b in settled if b.get("result") == 0]
    total_stake = sum(float(b.get("stake") or 0.0) for b in settled)
    return {
        "count": len(settled),
        "wins": len(wins),
        "losses": len(losses),
        "pnl": pnl,
        "roi": (pnl / total_stake) if total_stake > 0 else None,
        "total_stake": total_stake,
    }


def _load_server_class() -> Any:
    """Return FastMCP (mcp 1.x) or MCPServer (mcp 2.x).

    The SDK renamed ``FastMCP`` to ``MCPServer`` in 2.0 while keeping the same
    decorator surface we use here, so accept whichever is installed.
    """
    import importlib

    for module_name, attr in (
        ("mcp.server.fastmcp", "FastMCP"),
        ("mcp.server.mcpserver", "MCPServer"),
    ):
        try:
            module = importlib.import_module(module_name)
        except Exception:
            continue
        candidate = getattr(module, attr, None)
        if candidate is not None:
            return candidate
    raise RuntimeError("MCP support is not installed. Install with: pip install -e '.[mcp]'")


def build_server(settings: Settings | None = None):
    """Create a FastMCP server. Import is lazy so base install stays lightweight."""
    FastMCP = _load_server_class()

    settings = settings or Settings()
    mcp = FastMCP("betdash")

    @mcp.tool()
    def betdash_status() -> str:
        """Read-only BetDash status: DB counts, adapter health summary, training state."""
        return _json(status_payload(settings))

    @mcp.tool()
    def betdash_adapter_health() -> str:
        """List per-bookmaker adapter health (status, errors, freshness, parse stats)."""
        return _json(adapter_health_payload(settings))

    @mcp.tool()
    def betdash_signals(limit: int = 20, min_edge: float = 0.03) -> str:
        """List model-vs-market edge candidates (read-only; not betting advice)."""
        return _json(signals_payload(limit=limit, min_edge=min_edge, settings=settings))

    @mcp.tool()
    def betdash_predictions(limit: int = 50, model_run_id: str | None = None) -> str:
        """List recent stored predictions."""
        return _json(predictions_payload(limit=limit, model_run_id=model_run_id, settings=settings))

    @mcp.tool()
    def betdash_latest_snapshots(event_uid: str) -> str:
        """Get latest odds snapshots for a canonical event_uid."""
        return _json(latest_snapshots_payload(event_uid=event_uid, settings=settings))

    @mcp.tool()
    def betdash_events(query: str = "", limit: int = 50) -> str:
        """Search canonical events by uid/league/participant text."""
        return _json(events_payload(query=query, limit=limit, settings=settings))

    @mcp.tool()
    def betdash_open_positions() -> str:
        """List unsettled journal bets (read-only)."""
        return _json(open_positions_payload(settings=settings))

    @mcp.tool()
    def betdash_report() -> str:
        """Return aggregated bet journal report (read-only)."""
        return _json(report_payload(settings=settings))

    return mcp


def main() -> None:
    server = build_server()
    server.run()


if __name__ == "__main__":
    main()  # pragma: no cover - module entrypoint
