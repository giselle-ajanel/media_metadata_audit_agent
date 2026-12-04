"""Read-only tools the agent can call. None of them write data.

The agent sees System A, its provenance, and System B. It never sees answer_key.csv.
"""
import pandas as pd
from rapidfuzz import fuzz, process

import config
from rules import POLICIES, normalize

SYSTEMS = {"catalog": "system_a", "asset_management": "system_b"}
_store: dict = {}


def use_data(data_dir=config.DATA_DIR):
    """Load the systems once. Tests point this at a temporary folder."""
    read = lambda name: pd.read_csv(data_dir / name, dtype=str, keep_default_na=False)
    _store.clear()
    for system, prefix in SYSTEMS.items():
        _store[system] = {"bands": read(f"{prefix}_bands.csv"), "members": read(f"{prefix}_memberships.csv")}
    _store["provenance"] = read("system_a_provenance.csv")


def _data():
    if not _store:
        use_data()
    return _store


def lookup_record(system: str, entity: str) -> dict:
    """Look up a band, an artist, or a membership ("Artist @ Band") in one system.

    Args:
        system: "catalog" (System A) or "asset_management" (System B).
        entity: a band name, an artist name, or "Artist @ Band".
    """
    if system not in SYSTEMS:
        return {"error": f"system must be one of {list(SYSTEMS)}"}
    d = _data()[system]
    bands, members = d["bands"], d["members"]
    if " @ " in entity:
        artist, band = entity.split(" @ ", 1)
        rows = members[(members.artist == artist) & (members.band == band)]
        return {"found": not rows.empty, "kind": "membership", "rows": rows.to_dict("records"),
                "artist_exists": artist in set(members.artist), "band_exists": band in set(bands.band)}
    if entity in set(bands.band):
        band = bands[bands.band == entity].iloc[0].to_dict()
        result = {"found": True, "kind": "band", **band,
                  "members": members[members.band == entity][["artist", "role", "connection_type"]].to_dict("records")}
        if system == "catalog":
            prov = _data()["provenance"]
            rows = prov[prov.band == entity]
            if not rows.empty:
                result["source_disagreement"] = rows[["field", "value", "source_rows"]].to_dict("records")
        return result
    if entity in set(members.artist):
        rows = members[members.artist == entity].merge(bands, on="band", how="left")
        return {"found": True, "kind": "artist", "memberships": rows.to_dict("records")}
    return {"found": False, "entity": entity}


def compare_records(entity: str) -> dict:
    """Show what both systems say about one entity, side by side, with the fields that differ.

    Args:
        entity: a band name, an artist name, or "Artist @ Band".
    """
    a = lookup_record("catalog", entity)
    b = lookup_record("asset_management", entity)
    diffs = []
    if a.get("kind") == "band" and b.get("kind") == "band":
        diffs = [f for f in ("genre", "formed_year") if str(a[f]).strip().lower() != str(b[f]).strip().lower()]
    return {"catalog": a, "asset_management": b, "fields_that_differ": diffs}


def search_similar_names(name: str) -> dict:
    """Find the closest band and artist names to `name` in both systems (fuzzy match, 0-100).

    Args:
        name: the name to search for.
    """
    out = {}
    for system in SYSTEMS:
        d = _data()[system]
        for kind, names in (("bands", d["bands"].band), ("artists", d["members"].artist)):
            choices = {n: normalize(n) for n in set(names)}
            hits = process.extract(normalize(name), choices, scorer=fuzz.ratio, limit=5)
            out[f"{system}_{kind}"] = [{"name": h[2], "score": round(h[1])} for h in hits if h[1] >= 60]
    return out


def get_policy(field: str) -> dict:
    """Return the business rule for a field. Policy rules are authoritative.

    Args:
        field: genre, formed_year, connection_type, band_name, artist_name, membership, identity, or general.
    """
    return {"field": field, "policy": POLICIES.get(field, "No policy for this field."),
            "general": POLICIES["general"]}


def catalog_sources_disagree(band: str, field: str) -> bool:
    """True if the Catalog's own source rows gave more than one value for this band field.
    Used by the routing code, not offered to the model as a tool."""
    prov = _data()["provenance"]
    return bool(((prov.band == band) & (prov.field == field)).any())


TOOLS = {f.__name__: f for f in (lookup_record, compare_records, search_similar_names, get_policy)}
