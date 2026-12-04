"""The only code that writes data, and only after a human approves.

Approved fixes go to data/system_b_corrected.csv (a flat copy of System B in the
original CSV's shape). Every decision, approved or not, is appended to
data/audit_log.jsonl. Nothing here rewrites or deletes a log line.
"""
import json
from datetime import datetime, timezone

import pandas as pd

import config

CORRECTED = config.DATA_DIR / "system_b_corrected.csv"
AUDIT_LOG = config.DATA_DIR / "audit_log.jsonl"
NO_WRITE = ("needs_human", "no_change", "")


def flat_system_b(data_dir=config.DATA_DIR) -> pd.DataFrame:
    read = lambda name: pd.read_csv(data_dir / name, dtype=str, keep_default_na=False)
    flat = read("system_b_memberships.csv").merge(read("system_b_bands.csv"), on="band", how="left").fillna("")
    flat = flat.rename(columns={"artist": "ArtistName", "role": "Role", "band": "BandName", "genre": "Genre",
                                "formed_year": "FormedYear", "connection_type": "ConnectionType"})
    return flat[["ArtistName", "Role", "BandName", "Genre", "FormedYear", "ConnectionType"]]


def load_corrected(path=CORRECTED) -> pd.DataFrame:
    if path.exists():
        return pd.read_csv(path, dtype=str, keep_default_na=False)
    return flat_system_b(path.parent)


def apply_fix(df: pd.DataFrame, issue: dict, value: str) -> tuple[pd.DataFrame, str, str]:
    """Return (new table, value before, value after). Leaves `df` untouched."""
    df = df.copy()
    field, target = issue["field"], issue["b_entity"]
    if value in NO_WRITE or field == "identity":
        return df, issue["value_b"], issue["value_b"]

    if field in ("genre", "formed_year"):
        col = "Genre" if field == "genre" else "FormedYear"
        rows = df.BandName == target
        before = ", ".join(sorted(set(df.loc[rows, col])))
        df.loc[rows, col] = value
        return df, before, value

    if field in ("band_name", "artist_name"):
        col = "BandName" if field == "band_name" else "ArtistName"
        names = target.split(" ~ ") if " ~ " in target else [target]  # a lookalike pair merges both names
        df.loc[df[col].isin(names), col] = value
        return df, " | ".join(names), value

    artist, band = target.split(" @ ", 1)
    rows = (df.ArtistName == artist) & (df.BandName == band)
    if field == "membership" and value == "remove":
        return df[~rows].reset_index(drop=True), target, "(removed)"
    if field == "connection_type":
        before = ", ".join(sorted(set(df.loc[rows, "ConnectionType"])))
        df.loc[rows, "ConnectionType"] = value
        return df, before, value
    raise ValueError(f"don't know how to apply {value!r} to {field}")


def record_decision(issue: dict, decision: str, value: str, note: str,
                    corrected_path=CORRECTED, log_path=AUDIT_LOG) -> dict:
    """Apply an approved or edited fix, then append the decision to the audit log."""
    before = after = issue["value_b"]
    if decision in ("approved", "edited"):
        df, before, after = apply_fix(load_corrected(corrected_path), issue, value)
        if value not in NO_WRITE and issue["field"] != "identity":
            df.to_csv(corrected_path, index=False)
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "issue_id": issue["issue_id"],
        "agent_proposal": {"classification": issue["classification"], "proposed_fix": issue["proposed_fix"]},
        "confidence": issue["confidence"],
        "decision": decision,
        "reviewer_note": note,
        "value_before": before,
        "value_after": after,
    }
    with log_path.open("a") as f:
        f.write(json.dumps(entry) + "\n")
    return entry


def read_log(log_path=AUDIT_LOG) -> list[dict]:
    return [json.loads(line) for line in log_path.open()] if log_path.exists() else []
