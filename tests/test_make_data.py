import hashlib

import pandas as pd

import config
import make_data


def read(d, name):
    return pd.read_csv(d / name, dtype=str, keep_default_na=False)


def test_same_seed_same_files(data_dir, tmp_path):
    make_data.build(config.SOURCE_CSV, tmp_path)
    for f in data_dir.glob("*.csv"):
        assert f.read_bytes() == (tmp_path / f.name).read_bytes(), f.name


def test_source_csv_is_not_modified(tmp_path):
    before = hashlib.md5(config.SOURCE_CSV.read_bytes()).hexdigest()
    make_data.build(config.SOURCE_CSV, tmp_path)
    assert hashlib.md5(config.SOURCE_CSV.read_bytes()).hexdigest() == before


def test_answer_key_shape_and_counts(data_dir):
    key = read(data_dir, "answer_key.csv")
    for col in ["issue_id", "type", "entity", "field", "value_a", "value_b", "correct_value", "is_decoy"]:
        assert col in key.columns
    planted = key[key.origin == "planted"]
    assert len(planted) == 60
    assert planted.type.value_counts().to_dict() == {t: 12 for t in
        ["duplicate", "conflict", "missing", "orphan", "policy_violation"]}
    assert (key.is_decoy == "True").sum() == 20
    assert key.issue_id.is_unique


def test_real_issues_are_labeled(data_dir):
    key = read(data_dir, "answer_key.csv")
    real = key[key.origin == "real"]
    assert set(real[real.type == "suspected_collision"].entity) == {"Mick Jones", "Nirvana"}
    assert (real.value_a == "Unknown").sum() == 13          # genre "Unknown" in the source
    assert ((real.field == "formed_year") & (real.type == "missing")).sum() == 20


def test_system_a_has_one_row_per_band(data_dir):
    bands = read(data_dir, "system_a_bands.csv")
    assert bands.band.is_unique
    clash = bands[bands.band == "The Clash"].iloc[0]
    assert clash.genre == "Reggae"  # most common source value (4 rows vs 2)


def test_planted_errors_are_really_in_system_b(data_dir):
    key = read(data_dir, "answer_key.csv")
    b_bands = read(data_dir, "system_b_bands.csv").set_index("band")
    b_mem = read(data_dir, "system_b_memberships.csv")
    planted = key[key.origin == "planted"]
    for r in planted[planted.type.isin(["conflict", "missing"]) | (planted.field == "formed_year")].itertuples():
        assert b_bands.loc[r.entity, r.field] == r.value_b
    for r in planted[planted.type == "duplicate"].itertuples():
        col = "band" if r.field == "band_name" else "artist"
        assert r.value_b in set(b_mem[col]) and r.entity not in set(b_mem[col])
    for r in planted[planted.type == "orphan"].itertuples():
        artist, band = r.entity.split(" @ ")
        assert ((b_mem.artist == artist) & (b_mem.band == band)).any()


def test_decoys_are_identical_in_both_systems(data_dir):
    a = read(data_dir, "system_a_bands.csv").set_index("band")
    b = read(data_dir, "system_b_bands.csv").set_index("band")
    for band, *_ in make_data.EARLY_BANDS + make_data.LOOKALIKE_BANDS:
        assert a.loc[band].equals(b.loc[band])
