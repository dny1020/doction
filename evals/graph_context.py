"""Synthetic graph-context coverage, outside the build gate.

Run: uv run python -m evals.graph_context
This measures expected evidence coverage on a small declared fixture, not real-wiki quality.
"""

import os
import time

from evals.retrieval import _create_database, _drop_database


def main():
    url = _create_database()
    os.environ["DATABASE_URL"] = url
    os.environ["SEMANTIC_SEARCH"] = "0"
    from app import db, knowledge

    try:
        db.init_db()
        uid = db.create_user("graph-eval@example.test", "unused-evaluation-hash")
        ws = db.ensure_default_workspace(uid)
        pages = {}
        for title in [
            "Project",
            "Service",
            "Runbook",
            "Decision",
            "Previous decision",
            "Older decision",
            "Unrelated",
        ]:
            pages[title] = db.create_page(
                uid, ws.id, title, f"## Operation\n\nOperation evidence for {title}."
            )
        for source, kind, target in [
            ("Service", "belongs_to", "Project"),
            ("Runbook", "applies_to", "Service"),
            ("Decision", "belongs_to", "Project"),
            ("Decision", "supersedes", "Previous decision"),
            ("Previous decision", "supersedes", "Older decision"),
        ]:
            knowledge.relate(
                uid,
                {
                    "workspace": ws.slug,
                    "slug": pages[source],
                    "target": pages[target],
                    "kind": kind,
                    "evidence": "Declared synthetic fixture edge",
                },
            )
        cases = [
            ("project decisions", "Project", ["Decision"]),
            ("service procedure", "Service", ["Runbook"]),
            ("decision ancestry", "Decision", ["Previous decision", "Older decision"]),
        ]
        print("Synthetic fixture; lexical retrieval; no production corpus or model-quality claim.")
        print("case                     depth  evidence coverage  unrelated hits  elapsed ms")
        for name, root, expected in cases:
            for depth in [1, 2]:
                started = time.perf_counter()
                result = knowledge.query_context(
                    uid,
                    {
                        "query": "operation",
                        "workspaces": [ws.slug],
                        "entity": pages[root],
                        "depth": depth,
                    },
                )
                hits = {c["slug"] for c in result["chunks"]}
                coverage = sum(pages[e] in hits for e in expected) / len(expected)
                print(
                    f"{name:24} {depth:5} {coverage:17.0%} "
                    f"{int(pages['Unrelated'] in hits):15} "
                    f"{(time.perf_counter() - started) * 1000:11.1f}"
                )
    finally:
        if db._pool:
            db._pool.close()
            db._pool = None
        _drop_database(url)


if __name__ == "__main__":
    main()
