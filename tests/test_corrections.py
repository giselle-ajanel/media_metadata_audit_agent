import json

import corrections


def issue(**over):
    i = {"issue_id": "C001", "field": "genre", "entity": "Heart", "b_entity": "Heart", "value_b": "Pop",
         "classification": "conflict", "proposed_fix": "Hard Rock", "confidence": 0.95}
    return {**i, **over}


def test_nothing_is_written_until_approval(data_dir, tmp_path):
    corrected, log = tmp_path / "corrected.csv", tmp_path / "audit.jsonl"
    b = corrections.flat_system_b(data_dir)
    band = b.BandName.iloc[0]
    (data_dir / "system_b_corrected.csv").unlink(missing_ok=True)
    corrections.record_decision(issue(b_entity=band), "rejected", "", "looks wrong",
                                corrected_path=data_dir / "system_b_corrected.csv", log_path=log)
    assert not (data_dir / "system_b_corrected.csv").exists()
    entry = corrections.record_decision(issue(b_entity=band), "approved", "Hard Rock", "ok",
                                        corrected_path=data_dir / "system_b_corrected.csv", log_path=log)
    out = corrections.load_corrected(data_dir / "system_b_corrected.csv")
    assert set(out[out.BandName == band].Genre) == {"Hard Rock"}
    assert entry["value_after"] == "Hard Rock"
    lines = [json.loads(x) for x in log.read_text().splitlines()]
    assert [x["decision"] for x in lines] == ["rejected", "approved"]  # append-only
    (data_dir / "system_b_corrected.csv").unlink()


def test_remove_orphan_and_rename(data_dir):
    b = corrections.flat_system_b(data_dir)
    row = b.iloc[0]
    target = f"{row.ArtistName} @ {row.BandName}"
    out, _, after = corrections.apply_fix(b, issue(field="membership", b_entity=target), "remove")
    assert len(out) == len(b) - 1 and after == "(removed)"
    out, before, after = corrections.apply_fix(b, issue(field="band_name", b_entity=row.BandName), "Renamed")
    assert row.BandName not in set(out.BandName) and after == "Renamed"
