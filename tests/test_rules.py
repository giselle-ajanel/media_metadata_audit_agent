import pandas as pd
import pytest

import rules


def frame(rows, cols):
    return pd.DataFrame(rows, columns=cols, dtype=str)


BAND_COLS = ["band", "genre", "formed_year"]
MEM_COLS = ["artist", "band", "role", "connection_type"]


@pytest.mark.parametrize("raw,expected", [
    ("The Foo Fighters", "foo fighters"), ("FOO  FIGHTERS ", "foo fighters"),
    ("Motörhead", "motorhead"), ("Echo & the Bunnymen", "echo and the bunnymen"),
])
def test_normalize(raw, expected):
    assert rules.normalize(raw) == expected


@pytest.mark.parametrize("year,bad", [("1994", False), ("1900", False), ("1899", True),
                                      ("2099", True), ("19x4", True), ("", False)])
def test_year_policy(year, bad):
    assert rules.year_violates_policy(year) is bad


def test_connection_type_policy():
    assert not rules.connection_type_violates_policy("Member")
    assert not rules.connection_type_violates_policy("Collaborator")
    assert rules.connection_type_violates_policy("Guest")


def test_resolve_name_exact_normalized_fuzzy_none():
    known = ["Foo Fighters", "Dark Tranquillity", "Heart"]
    assert rules.resolve_name("Foo Fighters", known) == ("Foo Fighters", "exact")
    assert rules.resolve_name("The Foo Fighters", known) == ("Foo Fighters", "normalized")
    assert rules.resolve_name("Dark Tranqulility", known) == ("Dark Tranquillity", "fuzzy")
    assert rules.resolve_name("Velvet Harbor", known) == (None, "none")


def small_systems():
    a_bands = frame([["Foo Fighters", "Alternative Rock", "1994"], ["Heart", "Hard Rock", "1973"]], BAND_COLS)
    a_mem = frame([["Dave Grohl", "Foo Fighters", "Drums", "Member"],
                   ["Ann Wilson", "Heart", "Voice", "Member"]], MEM_COLS)
    return a_bands, a_mem


def types_by_field(cands):
    return {(c["entity"], c["field"]): c["type"] for c in cands}


def test_identical_systems_give_no_candidates():
    a_bands, a_mem = small_systems()
    assert rules.find_candidates(a_bands, a_mem, a_bands.copy(), a_mem.copy()) == []


def test_each_error_type_is_detected():
    a_bands, a_mem = small_systems()
    b_bands = frame([["The Foo Fighters", "Alternative Rock", ""], ["Heart", "Pop", "1973"]], BAND_COLS)
    b_mem = frame([["Dave Grohl", "The Foo Fighters", "Drums", "Guest"],
                   ["Ann Wilson", "Heart", "Voice", "Member"],
                   ["Nobody Known", "Heart", "Voice", "Member"]], MEM_COLS)
    found = types_by_field(rules.find_candidates(a_bands, a_mem, b_bands, b_mem))
    assert found[("Foo Fighters", "band_name")] == "duplicate"
    assert found[("Foo Fighters", "formed_year")] == "missing"
    assert found[("Heart", "genre")] == "conflict"
    assert found[("Nobody Known @ Heart", "membership")] == "orphan"
    assert found[("Dave Grohl @ Foo Fighters", "connection_type")] == "policy_violation"


def test_policy_wins_over_conflict_and_is_authoritative():
    a_bands, a_mem = small_systems()
    b_bands = a_bands.copy()
    b_bands.loc[b_bands.band == "Heart", "formed_year"] = "2099"
    [c] = rules.find_candidates(a_bands, a_mem, b_bands, a_mem.copy())
    assert (c["type"], c["authoritative"], c["suggested_fix"]) == ("policy_violation", True, "1973")


def test_early_year_is_a_soft_flag():
    a_bands, a_mem = small_systems()
    a_bands.loc[a_bands.band == "Heart", "formed_year"] = "1927"
    [c] = rules.find_candidates(a_bands, a_mem, a_bands.copy(), a_mem.copy())
    assert c["rules"] == ["unusual_early_year"] and not c["authoritative"]


def test_on_generated_data_every_planted_issue_is_found(data_dir):
    key = pd.read_csv(data_dir / "answer_key.csv", dtype=str, keep_default_na=False)
    cands = rules.run(data_dir)
    found = {(c["entity"].lower(), c["field"]) for c in cands}
    planted = key[key.origin == "planted"]
    missed = [r.entity for r in planted.itertuples() if (r.entity.lower(), r.field) not in found]
    assert missed == []
    keys = {(e.lower(), f) for e, f in zip(key.entity, key.field)}
    assert all((c["entity"].lower(), c["field"]) in keys for c in cands)  # no unlabeled flags
