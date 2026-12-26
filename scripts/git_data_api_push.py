#!/usr/bin/env python3
"""Push local file changes to a branch via GitHub Git Data API (one commit).

Requires: GITHUB_TOKEN with contents:write on the target repo.
Optional: httpx (preferred) or urllib from the stdlib.

  export GITHUB_TOKEN=ghp_...
  python scripts/git_data_api_push.py \\
    --owner pelsvals-arch --repo bps --branch grok/perf-2026-12-25 \\
    --message "fix: Python 3 except + SQLite/WAL wiring" \\
    -- $(git diff --name-only origin/grok/perf-2026-12-25)

Or pass paths explicitly after --.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

try:
    import httpx  # type: ignore
except ImportError:
    httpx = None


def request(method: str, url: str, token: str, body: dict | None = None) -> dict:
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "bps-git-data-api-push",
    }
    if httpx is not None:
        r = httpx.request(method, url, headers=headers, json=body, timeout=120.0)
        if r.status_code >= 400:
            raise SystemExit(f"{method} {url} -> {r.status_code}: {r.text}")
        return r.json() if r.content else {}

    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            raw = resp.read()
            return json.loads(raw.decode()) if raw else {}
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"{method} {url} -> {exc.code}: {exc.read().decode()}") from exc


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--owner", default="pelsvals-arch")
    p.add_argument("--repo", default="bps")
    p.add_argument("--branch", default="grok/perf-2026-12-25")
    p.add_argument("--message", required=True)
    p.add_argument("--force", action="store_true", help="Allow non-fast-forward ref update")
    p.add_argument("paths", nargs="+", help="Repo-relative file paths to upload")
    args = p.parse_args()

    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        raise SystemExit("Set GITHUB_TOKEN (or GH_TOKEN) with contents:write")

    root = Path.cwd()
    files: list[tuple[str, bytes]] = []
    for rel in args.paths:
        path = root / rel
        if not path.is_file():
            raise SystemExit(f"missing file: {rel}")
        files.append((rel.replace("\\", "/"), path.read_bytes()))

    api = f"https://api.github.com/repos/{args.owner}/{args.repo}"

    # 1) current tip of the branch
    ref = request("GET", f"{api}/git/ref/heads/{args.branch}", token)
    parent_sha = ref["object"]["sha"]
    print(f"parent {parent_sha}")

    # 2) parent commit -> base tree
    parent = request("GET", f"{api}/git/commits/{parent_sha}", token)
    base_tree = parent["tree"]["sha"]
    print(f"base_tree {base_tree}")

    # 3) blob per file
    tree_items: list[dict] = []
    for rel, data in files:
        blob = request(
            "POST",
            f"{api}/git/blobs",
            token,
            {
                "content": base64.b64encode(data).decode("ascii"),
                "encoding": "base64",
            },
        )
        tree_items.append(
            {"path": rel, "mode": "100644", "type": "blob", "sha": blob["sha"]}
        )
        print(f"blob {rel} ({len(data)} B) -> {blob['sha'][:12]}")

    # 4) new tree rooted at base_tree
    tree = request(
        "POST",
        f"{api}/git/trees",
        token,
        {"base_tree": base_tree, "tree": tree_items},
    )
    print(f"tree {tree['sha']}")

    # 5) commit
    commit = request(
        "POST",
        f"{api}/git/commits",
        token,
        {
            "message": args.message,
            "tree": tree["sha"],
            "parents": [parent_sha],
        },
    )
    print(f"commit {commit['sha']}")

    # 6) move branch ref
    request(
        "PATCH",
        f"{api}/git/refs/heads/{args.branch}",
        token,
        {"sha": commit["sha"], "force": bool(args.force)},
    )
    print(f"updated refs/heads/{args.branch} -> {commit['sha']}")
    print(f"https://github.com/{args.owner}/{args.repo}/commit/{commit['sha']}")


if __name__ == "__main__":
    main()
