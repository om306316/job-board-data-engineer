"""Read-only, count-only employer coverage for one completed collection."""
import html
import json
import re
import sqlite3
from pathlib import Path

from .companies import COMPANIES, COMPANY_ALIASES
from .privacy import public_text
from .store import StateError


ROOT = Path(__file__).resolve().parents[1]
COUNTS = ("new_discoveries", "newly_verified", "retained_older_verified", "review_candidates")


def latest_observations(directory):
    database = Path(directory).resolve() / "tracker.sqlite3"
    if not database.is_file():
        raise StateError("No tracker state for coverage report")
    connection = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("BEGIN")
        run = connection.execute("SELECT id,started,finished,status FROM runs ORDER BY started DESC LIMIT 1").fetchone()
        if not run or not run["finished"] or run["status"] not in ("complete", "incomplete"):
            raise StateError("Latest collection did not finish; no current coverage report")
        observations = {v["company"]: v for v in connection.execute("SELECT * FROM coverage WHERE run_id=?", (run["id"],))}
        totals = {r["company"]: r for r in connection.execute("""
            SELECT company, SUM(last_verified=? AND first_discovered=?) AS new_discoveries,
                   SUM(last_verified=?) AS newly_verified, SUM(last_verified<?) AS retained_older_verified
            FROM jobs WHERE active=1 AND eligible=1 GROUP BY company""", (run["finished"],)*4)}
    finally:
        connection.close()
    return dict(run), observations, totals


def build_report(directory=None):
    run, observations, totals = latest_observations(directory) if directory is not None else (None, {}, {})
    registry = {c.name: c for c in COMPANIES}
    catalog = json.loads((ROOT / "docs" / "employer-sources.json").read_text(encoding="utf-8"))
    roster = json.loads((ROOT / "tests" / "employer_roster.json").read_text(encoding="utf-8"))
    requested = roster["requested"]
    mapping = {name: list(COMPANY_ALIASES.get(name, (name,))) for name in requested}
    documented = catalog["requested_name_mapping"]
    if (len(registry) != len(COMPANIES) or len(requested) != len(mapping) or len(documented) != len(mapping)
            or {m["requested"]: m["sources"] for m in documented} != mapping
            or not set(roster["previous"]) <= registry.keys()
            or any(not ids or len(ids) != len(set(ids)) or not set(ids) <= registry.keys() for ids in mapping.values())
            or len(catalog["sources"]) != len(registry)
            or {c["company"]: (c["career_url"], c["reader"], c["board"], tuple(c["additional_urls"]))
                for c in catalog["sources"]} != {c.name: (c.career_url, c.kind, c.board, c.additional_urls) for c in COMPANIES}
            or observations.keys() - registry.keys()):
        raise StateError("Registry, catalog, roster mapping or observed source identities disagree")

    sources = {}
    for name, company in registry.items():
        row, counts = observations.get(name), totals.get(name)
        sources[name] = {
            "source": name, "official_urls": [company.career_url, *company.additional_urls], "reader": company.kind,
            "status": row["status"] if row else "not_attempted", "last_attempt": row["attempted_at"] if row else None,
            "scope": row["scope"] if row else None, "inventory_count": row["inventory_count"] if row else None,
            "observed_source": public_text(row["source"]) if row else None,
            "reported_listings": row["seen"] if row else None,
            "failure_kind": row["failure_kind"] if row else "no_source_outcome",
            "blockers": [public_text(e) for e in json.loads(row["errors"])] if row else ["No outcome recorded for this run"],
            "confirmed_matches": row["eligible"] if row else None, "review_candidates": row["needs_review"] if row else None,
            **{k: counts[k] if counts else (0 if row else None) for k in COUNTS[:-1]},
        }
    mapped_ids = {name for ids in mapping.values() for name in ids}
    employers = []
    for name, ids in [*mapping.items(), *((s, [s]) for s in registry if s not in mapped_ids)]:
        boards = [sources[i] for i in ids]
        statuses = {b["status"] for b in boards}
        status = next(iter(statuses)) if len(statuses) == 1 else "incomplete"
        employers.append({
            "name": name, "requested": name in mapping, "sources": ids, "status": status,
            **{k: sum(b[k] for b in boards) if all(b[k] is not None for b in boards) else None
               for k in (*COUNTS, "confirmed_matches", "inventory_count")},
        })
    return {"schema_version": 1, "run": run, "requested_names": len(requested),
            "configured_sources": len(sources), "observed_sources": len(observations),
            "reader_kinds": len({c.kind for c in COMPANIES}), "previous_sources": len(roster["previous"]),
            "extra_sources": len(registry.keys()-mapped_ids), "employers": employers, "sources": list(sources.values())}


def cell(value):
    if value is None:
        return "Unavailable"
    return re.sub(r"([\\|`\[\]*_])", r"\\\1", html.escape(" ".join(str(value).split()))).replace("@", "&#64;")


def markdown(report):
    observed = ("Latest collection: {} to {} (UTC).".format(report["run"]["started"], report["run"]["finished"])
                if report["run"] else "Registry only: no collection has been run for this report.")
    lines = ["# Data Engineer Job Radar: employer coverage", "",
             "{} {}/{} configured sources returned an outcome; "
             "{} requested employer names, {} additional source entries.".format(
                 observed, report["observed_sources"],
                 report["configured_sources"], report["requested_names"], report["extra_sources"]), "",
             "Verified this run includes first discoveries. Retained means still active but not verified this run. "
             "Review candidates are counts only, never confirmed matches. Unavailable inventory counts are not zero. "
             "No confirmed match does not mean no vacancies. Shared boards can appear under more than one alias; "
             "do not sum employer rows for a global total.", "",
             "## Employer outcomes", "",
             "| Employer | Roster | Sources | Outcome | Inventory | Confirmed this run | First discoveries | Retained | Review |",
             "|---|---|---|---|---:|---:|---:|---:|---:|"]
    for row in report["employers"]:
        values = (row["name"], "Requested" if row["requested"] else "Additional", "; ".join(row["sources"]),
                  row["status"], row["inventory_count"], row["confirmed_matches"], row["new_discoveries"],
                  row["retained_older_verified"], row["review_candidates"])
        lines.append("| " + " | ".join(cell(v) for v in values) + " |")
    lines.extend(["", "## Source outcomes", "",
                  "| Source | Official inventories | Last attempt (UTC) | Scope | Outcome | Inventory | "
                  "Verified this run | First discoveries | Retained | Review | Blocker |",
                  "|---|---|---|---|---|---:|---:|---:|---:|---:|---|"])
    for row in report["sources"]:
        blockers = list(dict.fromkeys(row["blockers"]))
        blocker = "; ".join(blockers[:2])[:420]
        if len(blockers) > 2:
            blocker += " (+{} more in JSON)".format(len(blockers)-2)
        values = (row["source"], " ; ".join(row["official_urls"]), row["last_attempt"], row["scope"], row["status"],
                  row["inventory_count"], row["newly_verified"], row["new_discoveries"], row["retained_older_verified"],
                  row["review_candidates"], ((row["failure_kind"] or "") + ": " + blocker).strip(": ") or "None reported")
        lines.append("| " + " | ".join(cell(v) for v in values) + " |")
    return "\n".join(lines) + "\n"
