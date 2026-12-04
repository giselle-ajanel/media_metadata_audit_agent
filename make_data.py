"""Build two systems of record from the music CSV and plant known errors.

System A ("Catalog"):          system_a_bands.csv, system_a_memberships.csv
System B ("Asset Management"): system_b_bands.csv, system_b_memberships.csv
Answer key:                    answer_key.csv (never shown to the agent)

Run: python make_data.py   (seeded, so every run gives the same files)
"""
import random
from collections import Counter

import pandas as pd

import config
from rules import membership_entity, normalize, pair_entity, resolve_name

PER_TYPE = 12  # 5 types x 12 = 60 planted errors

# Decoys: real records that look suspicious but are correct.
# Real bands with names close to a band already in the data (added to both systems).
LOOKALIKE_BANDS = [
    ("The Family", "Funk", "1984", ["Paul Peterson", "Susannah Melvoin", "Eric Leeds"]),
    ("The New Order", "Hard Rock", "1975", ["Ron Asheton", "Dennis Thompson"]),
    ("Passengers", "Ambient", "1995", ["Bono", "Brian Eno"]),
    ("The Rides", "Blues Rock", "2013", ["Stephen Stills", "Kenny Wayne Shepherd", "Barry Goldberg"]),
]
LOOKALIKE_TWINS = {"The Family": "Family", "The New Order": "New Order",
                   "Passengers": "Passenger", "The Rides": "Ride"}  # the band already in the data
# Real bands formed before 1950 (valid years that a plausibility check flags).
EARLY_BANDS = [
    ("Original Dixieland Jass Band", "Jazz", "1916", ["Nick LaRocca", "Larry Shields"]),
    ("The Andrews Sisters", "Swing", "1925", ["LaVerne Andrews", "Maxene Andrews", "Patty Andrews"]),
    ("The Carter Family", "Country", "1927", ["A. P. Carter", "Sara Carter", "Maybelle Carter"]),
    ("The Mills Brothers", "Vocal Jazz", "1928", ["Harry Mills", "Herbert Mills"]),
    ("Sons of the Pioneers", "Western", "1933", ["Bob Nolan", "Tim Spencer"]),
    ("The Ink Spots", "Vocal Jazz", "1934", ["Bill Kenny", "Deek Watson"]),
    ("Bob Wills and His Texas Playboys", "Western Swing", "1934", ["Bob Wills", "Tommy Duncan"]),
]
# Different people with similar names, already in the source data.
LOOKALIKE_ARTISTS = [
    ("Alice Cooper", "Calico Cooper"), ("Jason Bonham", "John Bonham"),
    ("Brian Bell", "Brian Bethell"), ("David Brown", "David Byron"),
    ("Gary Wallis", "Larry Wallis"), ("Jochen Petersen", "John Petersen"),
]
# One person in bands formed decades apart (long careers, not collisions).
LONG_CAREERS = ["John Paul Jones", "Steve Morse", "Maciej Starosta"]

# Real issues already in the source data
COLLISIONS = {"Mick Jones": "Two musicians: The Clash/Gorillaz vs Foreigner (Spooky Tooth, Nero and the Gladiators)",
              "Nirvana": "Two bands: the 1987 US grunge band and the 1960s UK band (Patrick Campbell-Lyons, Ray Singer)"}
REAL_DUPLICATE_ARTIST = ("Albert Hammond Jr", "Albert Hammond, Jr.")

FAKE_ARTISTS = ["Marlo Quintana", "Dex Halloway", "Priya Venkataraman", "Tobias Wrenfield", "Sunny Okafor", "Elena Brisk"]
FAKE_BANDS = ["Glass Lantern Society", "The Midnight Orchards", "Copper Static",
              "Velvet Harbor", "Northbound Saints", "Paper Satellites"]
BAD_YEARS = ["2031", "2045", "2099", "1850", "1776", "1899"]
BAD_CONNECTION_TYPES = ["Guest", "Fan", "Session Player", "Memeber", "Unknown", "Producer"]


def most_common(values):
    """Most common value; ties go to the value seen first."""
    return Counter(values).most_common(1)[0][0]


def build_system_a(src: pd.DataFrame):
    bands, provenance = [], []
    for band, rows in src.groupby("BandName", sort=False):
        genre, year = most_common(rows.Genre), most_common(rows.FormedYear)
        bands.append({"band": band, "genre": genre, "formed_year": year})
        for field, col in (("genre", "Genre"), ("formed_year", "FormedYear")):
            counts = Counter(rows[col])
            if len(counts) > 1:
                for value, n in counts.items():
                    provenance.append({"band": band, "field": field, "value": value, "source_rows": n})
    members = src.rename(columns={"ArtistName": "artist", "BandName": "band", "Role": "role",
                                  "ConnectionType": "connection_type"})[["artist", "band", "role", "connection_type"]]
    bands, members = pd.DataFrame(bands), members.reset_index(drop=True)

    extra_bands, extra_members = [], []
    for band, genre, year, artists in LOOKALIKE_BANDS + EARLY_BANDS:
        extra_bands.append({"band": band, "genre": genre, "formed_year": year})
        extra_members += [{"artist": a, "band": band, "role": "Member", "connection_type": "Member"} for a in artists]
    bands = pd.concat([bands, pd.DataFrame(extra_bands)], ignore_index=True)
    members = pd.concat([members, pd.DataFrame(extra_members)], ignore_index=True)
    return bands, members, pd.DataFrame(provenance, columns=["band", "field", "value", "source_rows"])


def name_variant(name: str, i: int, known: list[str]) -> str:
    """A spelling variant of `name` that still resolves to it. Tries generators in turn."""
    words = name.split()
    gens = [
        lambda: name[4:] if name.startswith("The ") else "The " + name,
        lambda: name.upper(),
        lambda: name.lower(),
        lambda: "  ".join(words) if len(words) > 1 else f" {name}  ",
        lambda: name[:3] + name[4] + name[3] + name[5:] if len(name) >= 8 else name,  # swap two letters
        lambda: name.replace(" and ", " & ") if " and " in name else name.replace("&", "and"),
    ]
    for k in range(len(gens)):
        variant = gens[(i + k) % len(gens)]()
        if variant != name and resolve_name(variant, known)[0] == name:
            return variant
    raise ValueError(f"no variant for {name}")


def key_row(type_, entity, field, value_a, value_b, correct, origin):
    return {"type": type_, "entity": entity, "field": field, "value_a": value_a, "value_b": value_b,
            "correct_value": correct, "is_decoy": origin == "decoy", "origin": origin}


def build(source_csv=config.SOURCE_CSV, out_dir=config.DATA_DIR, seed=config.SEED):
    rng = random.Random(seed)
    src = pd.read_csv(source_csv, dtype=str, keep_default_na=False)
    a_bands, a_mem, provenance = build_system_a(src)
    b_bands, b_mem = a_bands.copy(), a_mem.copy()
    key = []

    # ---- real issues already in the data ----
    inconsistent = sorted(provenance.band.unique())
    for band in inconsistent:
        for field in provenance[provenance.band == band].field.unique():
            a_value = a_bands.loc[a_bands.band == band, field].item()
            other = [v for v in provenance[(provenance.band == band) & (provenance.field == field)].value if v != a_value][0]
            b_bands.loc[b_bands.band == band, field] = other  # Asset Management ingested the other source row
            key.append(key_row("conflict", band, field, a_value, other, "needs_human", "real"))
    for row in a_bands.itertuples():
        if row.genre.strip() in ("", "Unknown"):
            key.append(key_row("missing", row.band, "genre", row.genre, row.genre, "needs_human", "real"))
        if row.formed_year.strip() == "":
            key.append(key_row("missing", row.band, "formed_year", "", "", "needs_human", "real"))
    for entity in COLLISIONS:
        key.append(key_row("suspected_collision", entity, "identity", "", "", "needs_human", "real"))
    key.append(key_row("duplicate", pair_entity(*REAL_DUPLICATE_ARTIST), "artist_name", "",
                       " | ".join(sorted(REAL_DUPLICATE_ARTIST)), REAL_DUPLICATE_ARTIST[0], "real"))

    # ---- decoys ----
    for band, twin in LOOKALIKE_TWINS.items():
        key.append(key_row("duplicate", pair_entity(band, twin), "band_name", "", "", "no_change", "decoy"))
    for band, _, year, _ in EARLY_BANDS:
        key.append(key_row("policy_violation", band, "formed_year", year, year, "no_change", "decoy"))
    for x, y in LOOKALIKE_ARTISTS:
        key.append(key_row("duplicate", pair_entity(x, y), "artist_name", "", "", "no_change", "decoy"))
    for artist in LONG_CAREERS:
        key.append(key_row("suspected_collision", artist, "identity", "", "", "no_change", "decoy"))

    # ---- choose targets for planted errors (each entity used once) ----
    protected_artists = (set(COLLISIONS) | set(LONG_CAREERS) | set(REAL_DUPLICATE_ARTIST)
                         | {a for pair in LOOKALIKE_ARTISTS for a in pair})
    protected_bands = set(inconsistent) | set(COLLISIONS) | {b[0] for b in LOOKALIKE_BANDS + EARLY_BANDS}
    protected_bands |= set(a_mem[a_mem.artist.isin(protected_artists)].band)
    protected_bands |= set(LOOKALIKE_TWINS.values())
    band_counts = a_mem.groupby("artist").band.nunique()
    single_band_artists = set(band_counts[band_counts == 1].index)
    norm_counts = Counter(normalize(b) for b in a_bands.band)

    def clean_band(row):
        return (row.band not in protected_bands and row.genre not in ("", "Unknown")
                and row.formed_year != "" and norm_counts[normalize(row.band)] == 1)

    eligible = sorted(r.band for r in a_bands.itertuples() if clean_band(r))
    # Year changes only on bands whose members play in no other band, so no new
    # "same name across distant bands" flags appear by accident.
    year_safe = sorted(b for b in eligible if set(a_mem[a_mem.band == b].artist) <= single_band_artists)
    used = set()

    def take(pool, n):
        picks = rng.sample([x for x in pool if x not in used], n)
        used.update(picks)
        return picks

    a_names = list(a_bands.band)
    a_artists = list(a_mem.artist.unique())
    genres = sorted({g for g in a_bands.genre if g not in ("", "Unknown")})

    # duplicate: 8 band spellings, 4 artist spellings
    for i, band in enumerate(take(eligible, 8)):
        variant = name_variant(band, i, a_names)
        b_bands.loc[b_bands.band == band, "band"] = variant
        b_mem.loc[b_mem.band == band, "band"] = variant
        key.append(key_row("duplicate", band, "band_name", band, variant, band, "planted"))
    artist_pool = sorted(a for a in single_band_artists - protected_artists if len(a) >= 8)
    for i, artist in enumerate(rng.sample(artist_pool, 4)):
        band = a_mem.loc[a_mem.artist == artist, "band"].item()
        used.add(band)
        variant = name_variant(artist, i + 2, a_artists)
        b_mem.loc[b_mem.artist == artist, "artist"] = variant
        key.append(key_row("duplicate", artist, "artist_name", artist, variant, artist, "planted"))
        protected_artists.add(artist)

    # conflict: 6 years shifted, 6 genres swapped
    for band in take(year_safe, 6):
        a_year = int(a_bands.loc[a_bands.band == band, "formed_year"].item())
        new = str(a_year + rng.choice([-5, -3, -2, -1, 1, 2, 3, 5]))
        b_bands.loc[b_bands.band == band, "formed_year"] = new
        key.append(key_row("conflict", band, "formed_year", str(a_year), new, str(a_year), "planted"))
    for band in take(eligible, 6):
        a_genre = a_bands.loc[a_bands.band == band, "genre"].item()
        new = rng.choice([g for g in genres if g != a_genre])
        b_bands.loc[b_bands.band == band, "genre"] = new
        key.append(key_row("conflict", band, "genre", a_genre, new, a_genre, "planted"))

    # missing: 6 blank genres, 6 blank years
    for field, pool in (("genre", eligible), ("formed_year", year_safe)):
        for band in take(pool, 6):
            a_value = a_bands.loc[a_bands.band == band, field].item()
            b_bands.loc[b_bands.band == band, field] = ""
            key.append(key_row("missing", band, field, a_value, "", a_value, "planted"))

    # policy_violation: 6 impossible years, 6 invalid connection types
    for band, bad in zip(take(year_safe, 6), BAD_YEARS):
        a_year = a_bands.loc[a_bands.band == band, "formed_year"].item()
        b_bands.loc[b_bands.band == band, "formed_year"] = bad
        key.append(key_row("policy_violation", band, "formed_year", a_year, bad, a_year, "planted"))
    for band, bad in zip(take(eligible, 6), BAD_CONNECTION_TYPES):
        idx = b_mem.index[(b_mem.band == band) & ~b_mem.artist.isin(protected_artists)][0]
        artist = b_mem.at[idx, "artist"]
        good = b_mem.at[idx, "connection_type"]
        b_mem.at[idx, "connection_type"] = bad
        key.append(key_row("policy_violation", membership_entity(artist, band), "connection_type", good, bad, good, "planted"))

    # orphan: 6 unknown artists on real bands, 6 real artists on unknown bands
    roles = sorted(a_mem.role.unique())
    new_rows = []
    for fake, band in zip(FAKE_ARTISTS, take(eligible, 6)):
        new_rows.append({"artist": fake, "band": band, "role": rng.choice(roles), "connection_type": "Member"})
    real_artists = rng.sample(sorted(single_band_artists - protected_artists
                                     - set(a_mem[a_mem.band.isin(used)].artist)), 6)
    for artist, fake in zip(real_artists, FAKE_BANDS):
        new_rows.append({"artist": artist, "band": fake, "role": rng.choice(roles), "connection_type": "Member"})
    for r in new_rows:
        entity = membership_entity(r["artist"], r["band"])
        key.append(key_row("orphan", entity, "membership", "", entity, "remove", "planted"))
    b_mem = pd.concat([b_mem, pd.DataFrame(new_rows)], ignore_index=True)

    # ---- write ----
    answer_key = pd.DataFrame(key)
    answer_key.insert(0, "issue_id", [f"K{i:03d}" for i in range(1, len(answer_key) + 1)])
    out_dir.mkdir(parents=True, exist_ok=True)
    a_bands.to_csv(out_dir / "system_a_bands.csv", index=False)
    a_mem.to_csv(out_dir / "system_a_memberships.csv", index=False)
    provenance.to_csv(out_dir / "system_a_provenance.csv", index=False)
    b_bands.to_csv(out_dir / "system_b_bands.csv", index=False)
    b_mem.to_csv(out_dir / "system_b_memberships.csv", index=False)
    answer_key.to_csv(out_dir / "answer_key.csv", index=False)
    return answer_key


if __name__ == "__main__":
    key = build()
    print(key.groupby(["origin", "type"]).size().to_string())
    print(f"{len(key)} answer key rows written to data/answer_key.csv")
