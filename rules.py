"""Deterministic checks: compare System B (Asset Management) against System A (Catalog).

Every function here is plain Python with no model calls. The output is a list of
candidate issues for the agent to investigate. Policy hits are marked
authoritative: the agent may explain them but never dismiss them.
"""
import re
import unicodedata
from collections import defaultdict

import pandas as pd
from rapidfuzz import fuzz, process

import config

# Which check wins when several fire on the same (entity, field)
PRECEDENCE = ["policy_violation", "missing", "conflict", "duplicate", "orphan", "suspected_collision"]


# ---------- name helpers ----------

def normalize(name: str) -> str:
    """Lowercase, strip accents and punctuation, drop a leading 'the', collapse spaces."""
    s = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode()
    s = s.lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9 ]", "", s)
    s = " ".join(s.split())
    return s[4:] if s.startswith("the ") else s


def pair_entity(x: str, y: str) -> str:
    """Stable name for a pair of lookalike names."""
    return " ~ ".join(sorted([x.strip(), y.strip()]))


def membership_entity(artist: str, band: str) -> str:
    return f"{artist} @ {band}"


def resolve_name(name: str, known: list[str]) -> tuple[str | None, str]:
    """Match a name from one system to the other. Returns (match, how)."""
    if name in known:
        return name, "exact"
    norm_index = defaultdict(list)
    for k in known:
        norm_index[normalize(k)].append(k)
    hits = norm_index.get(normalize(name), [])
    if len(hits) == 1:
        return hits[0], "normalized"
    best = process.extractOne(normalize(name), {k: normalize(k) for k in known},
                              scorer=fuzz.ratio, score_cutoff=config.FUZZY_THRESHOLD)
    if best:
        return best[2], "fuzzy"
    return None, "none"


# ---------- policy (authoritative) ----------

def is_blank(value) -> bool:
    return str(value).strip() in ("", "Unknown")


def year_violates_policy(value) -> bool:
    s = str(value).strip()
    if s == "":
        return False  # blank is a 'missing' issue, not a range issue
    if not s.isdigit():
        return True
    return not (config.MIN_YEAR <= int(s) <= config.MAX_YEAR)


def connection_type_violates_policy(value) -> bool:
    return str(value).strip() not in config.ALLOWED_CONNECTION_TYPES


def fix_violates_policy(field: str, value: str) -> bool:
    """Used to stop the agent from proposing a value the policy forbids."""
    if field == "formed_year":
        return value.strip() == "" or year_violates_policy(value)
    if field == "connection_type":
        return connection_type_violates_policy(value)
    if field == "genre":
        return is_blank(value)
    return False


POLICIES = {
    "genre": "Required. Blank or 'Unknown' is a missing value. Catalog (System A) is the system of record.",
    "formed_year": f"Required. Must be a whole year from {config.MIN_YEAR} to {config.MAX_YEAR}. "
                   f"Years before {config.UNUSUAL_YEAR_BEFORE} are valid but rare and worth a check. "
                   "Catalog (System A) is the system of record.",
    "connection_type": f"Must be one of {sorted(config.ALLOWED_CONNECTION_TYPES)}.",
    "band_name": "One canonical spelling per band, as in the Catalog. Different real bands can have similar names.",
    "artist_name": "One canonical spelling per artist, as in the Catalog. Different people can have similar names.",
    "membership": "Every membership must point to an artist and a band that exist in the Catalog.",
    "identity": "One name must mean one entity. If two different people or bands share a name, a human must split them.",
    "general": "Policy rules are authoritative. Never invent values: if the evidence does not settle it, answer needs_human.",
}


# ---------- candidate building ----------

def _candidate(type_, entity, field, value_a, value_b, fix, rule, authoritative, b_entity=None):
    return {
        "type": type_, "entity": entity, "field": field,
        "value_a": str(value_a), "value_b": str(value_b),
        "suggested_fix": str(fix), "rules": [rule],
        "authoritative": authoritative, "b_entity": b_entity or entity,
    }


def _band_years(bands: pd.DataFrame) -> dict:
    years = {}
    for row in bands.itertuples():
        s = str(row.formed_year).strip()
        if s.isdigit() and not year_violates_policy(s):
            years[row.band] = int(s)
    return years


def find_candidates(a_bands, a_mem, b_bands, b_mem) -> list[dict]:
    found = []
    a_band_names = list(a_bands.band)
    a_artist_names = list(a_mem.artist.unique())
    a_band_rows = a_bands.set_index("band")

    # 1. Name resolution: B names that are not exact matches in A
    band_map, artist_map = {}, {}
    for name in b_bands.band.tolist() + b_mem.band.tolist():
        if name in band_map:
            continue
        match, how = resolve_name(name, a_band_names)
        band_map[name] = match
        if how in ("normalized", "fuzzy"):
            found.append(_candidate("duplicate", match, "band_name", match, name, match,
                                    f"{how}_name_match", False, b_entity=name))
    for name in b_mem.artist.unique():
        match, how = resolve_name(name, a_artist_names)
        artist_map[name] = match
        if how in ("normalized", "fuzzy"):
            found.append(_candidate("duplicate", match, "artist_name", match, name, match,
                                    f"{how}_name_match", False, b_entity=name))

    # 2. Band fields
    for row in b_bands.itertuples():
        a_name = band_map.get(row.band)
        if a_name is None:
            found.append(_candidate("orphan", row.band, "band_name", "", row.band, "remove",
                                    "band_not_in_catalog", True))
            continue
        a_row = a_band_rows.loc[a_name]
        for field in config.REQUIRED_BAND_FIELDS:
            va, vb = str(a_row[field]).strip(), str(getattr(row, field)).strip()
            a_ok = not is_blank(va) and not (field == "formed_year" and year_violates_policy(va))
            fix = va if a_ok else "needs_human"
            if is_blank(vb):
                found.append(_candidate("missing", a_name, field, va, vb, fix,
                                        "required_field", True, b_entity=row.band))
            elif field == "formed_year" and year_violates_policy(vb):
                found.append(_candidate("policy_violation", a_name, field, va, vb, fix,
                                        "year_out_of_range", True, b_entity=row.band))
            elif va.lower() != vb.lower():
                found.append(_candidate("conflict", a_name, field, va, vb, fix,
                                        "systems_disagree", False, b_entity=row.band))
            elif field == "formed_year" and int(vb) < config.UNUSUAL_YEAR_BEFORE:
                found.append(_candidate("policy_violation", a_name, field, va, vb, "needs_human",
                                        "unusual_early_year", False, b_entity=row.band))

    # 3. Memberships
    a_conn = {(r.artist, r.band): r.connection_type for r in a_mem.itertuples()}
    a_band_set = set(a_band_names)
    for row in b_mem.itertuples():
        artist = artist_map.get(row.artist) or row.artist
        band = band_map.get(row.band) or row.band
        entity = membership_entity(artist, band)
        b_entity = membership_entity(row.artist, row.band)
        if artist_map.get(row.artist) is None or band not in a_band_set:
            found.append(_candidate("orphan", entity, "membership", "", entity, "remove",
                                    "reference_not_in_catalog", True, b_entity=b_entity))
            continue
        if connection_type_violates_policy(row.connection_type):
            va = a_conn.get((artist, band), "")
            found.append(_candidate("policy_violation", entity, "connection_type", va,
                                    row.connection_type, va or "needs_human",
                                    "invalid_connection_type", True, b_entity=b_entity))

    # 4. Lookalike names inside System B (soft)
    for col, field in (("band", "band_name"), ("artist", "artist_name")):
        names = sorted(set(b_bands.band) if col == "band" else set(b_mem.artist))
        norms = [normalize(n) for n in names]
        scores = process.cdist(norms, norms, scorer=fuzz.ratio, score_cutoff=config.FUZZY_THRESHOLD)
        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                if scores[i][j]:
                    pair = pair_entity(names[i], names[j])
                    found.append(_candidate("duplicate", pair, field, "", f"{names[i]} | {names[j]}",
                                            "needs_human", "lookalike_names_in_system_b", False))

    # 5. Same artist name across bands formed far apart (soft)
    years = _band_years(b_bands)
    for artist, group in b_mem.groupby("artist"):
        ys = [years[b] for b in group.band if b in years]
        if ys and max(ys) - min(ys) >= config.COLLISION_SPAN_YEARS:
            bands = ", ".join(f"{b} ({years[b]})" for b in sorted(group.band, key=lambda b: years.get(b, 0)) if b in years)
            found.append(_candidate("suspected_collision", artist, "identity", "", bands,
                                    "needs_human", "name_spans_distant_bands", False))

    return _merge(found)


def _merge(found: list[dict]) -> list[dict]:
    """One candidate per (entity, field); keep the highest-precedence type, all rule names."""
    merged = {}
    for c in found:
        key = (c["entity"].lower(), c["field"])
        if key not in merged:
            merged[key] = c
            continue
        keep = merged[key]
        if PRECEDENCE.index(c["type"]) < PRECEDENCE.index(keep["type"]):
            c["rules"] = c["rules"] + keep["rules"]
            merged[key] = c
        else:
            keep["rules"] += c["rules"]
        merged[key]["authoritative"] = keep["authoritative"] or c["authoritative"]
    out = sorted(merged.values(), key=lambda c: (c["type"], c["entity"], c["field"]))
    for i, c in enumerate(out, 1):
        c["issue_id"] = f"C{i:03d}"
    return out


def load_systems(data_dir=config.DATA_DIR):
    read = lambda name: pd.read_csv(data_dir / name, dtype=str, keep_default_na=False)
    return (read("system_a_bands.csv"), read("system_a_memberships.csv"),
            read("system_b_bands.csv"), read("system_b_memberships.csv"))


def run(data_dir=config.DATA_DIR) -> list[dict]:
    return find_candidates(*load_systems(data_dir))


if __name__ == "__main__":
    candidates = run()
    pd.DataFrame(candidates).to_csv(config.DATA_DIR / "candidates.csv", index=False)
    print(pd.DataFrame(candidates).type.value_counts().to_string())
    print(f"{len(candidates)} candidates written to data/candidates.csv")
