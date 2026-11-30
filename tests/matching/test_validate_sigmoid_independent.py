"""Code tests only: every vector here is synthetic and never validation evidence."""

import copy
import csv
import hashlib
import json
import math
import os
import statistics
import subprocess
import sys
from fractions import Fraction

import numpy as np
import pytest

from app.embedding import text_embedding
from scripts.matching import compare_similarity_transforms as cst
from scripts.matching import validate_sigmoid_independent as vsi

QUERY_ROWS = [
    "Q01 | CORPORATE_EVENT | POP | - | - | - | pop music for a corporate event",
    "Q03 | CONCERT | ROCK,HIPHOP | - | - | - | rock or hip hop music for a concert",
    "Q04 | SMALL_VENUE | BALLAD,JAZZ,ACOUSTIC | - | - | - | ballad, jazz, or acoustic folk music for a small cafe performance",
    "Q05 | UNIVERSITY_FESTIVAL | ELECTRONIC | ENERGETIC | FAST | WITH_VOCALS | energetic fast-tempo electronic music with vocals for a university festival",
    "Q06 | CAMPUS_EVENT | HIPHOP | CHEERFUL | MEDIUM | MALE_VOCALS | cheerful mid-tempo hip hop music with male vocals for a campus event",
    "Q07 | WEDDING | JAZZ | CALM | SLOW | INSTRUMENTAL | calm slow-tempo instrumental jazz music for a wedding",
    "Q08 | WEDDING | POP,BALLAD | ROMANTIC | MEDIUM | FEMALE_VOCALS | romantic mid-tempo pop or ballad music with female vocals for a wedding",
    "Q09 | CONCERT | CLASSICAL | GRAND | - | INSTRUMENTAL | grand instrumental classical music for a concert",
    "Q10 | SMALL_VENUE | RNB_SOUL | EMOTIONAL | SLOW | FEMALE_VOCALS | emotional slow-tempo R&B music with female vocals for a small cafe performance",
    "Q11 | LOCAL_FESTIVAL | ACOUSTIC | CHEERFUL | - | WITH_VOCALS | cheerful acoustic folk music with vocals for a local festival",
    "Q12 | UNIVERSITY_FESTIVAL | ROCK | ENERGETIC | FAST | MALE_VOCALS | energetic fast-tempo rock music with male vocals for a university festival",
]
REAL = "independent_real"
QUERY_IDS = [row.split(" | ")[0] for row in QUERY_ROWS]
V1_QUERIES = vsi.ROOT / "docs/experiments/sigmoid-independent-validation/queries.json"
V1_QUERIES_SHA256 = "63ba58470ed496be1e1eb754615985a84d7ee8b560381be351f8eb3c01b973e2"


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# --- Frozen parameters -------------------------------------------------------


@pytest.fixture(scope="module")
def configs():
    return vsi.load_parameters()


def test_frozen_parameters_match_exactly(configs):
    stored = json.loads((cst.OUTPUT / "comparison.json").read_text(encoding="utf-8"))
    assert configs == stored["parameters"]
    assert list(configs) == [
        "baseline",
        "theoretical_linear",
        "quantile_linear",
        "piecewise",
        "sigmoid",
    ]
    assert configs["sigmoid"] == {
        "kind": "sigmoid",
        "midpoint": 0.25044742710888385,
        "slope": 16.433160890404157,
    }


def test_changed_comparison_file_rejected(tmp_path):
    path = tmp_path / "comparison.json"
    path.write_bytes((cst.OUTPUT / "comparison.json").read_bytes() + b" ")
    with pytest.raises(ValueError, match="comparison.json SHA"):
        vsi.load_parameters(path)


def test_script_never_names_the_fitting_function():
    with open(vsi.__file__, encoding="utf-8") as stream:
        assert "fit_candidates" not in stream.read()
    assert not hasattr(vsi, "fit_candidates")


def test_import_loads_no_model_or_plot_library():
    code = (
        "import sys; import scripts.matching.validate_sigmoid_independent; "
        "print(sorted({'msclap','transformers','matplotlib'} & set(sys.modules)))"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=vsi.ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    assert done.stdout.strip() == "[]"


# --- Queries and the Spring v1 rules (rule/digest comparison, not a Java run) --


MOODS = ["energetic", "cheerful", "emotional", "calm", "romantic", "grand"]
TEMPOS = {"SLOW": "slow-tempo", "MEDIUM": "mid-tempo", "FAST": "fast-tempo"}
GENRES = {
    "POP": "pop",
    "BALLAD": "ballad",
    "ROCK": "rock",
    "HIPHOP": "hip hop",
    "RNB_SOUL": "R&B",
    "JAZZ": "jazz",
    "ELECTRONIC": "electronic",
    "ACOUSTIC": "acoustic folk",
    "CLASSICAL": "classical",
    "TROT": "Korean trot",
}
VOCALS = {
    "WITH_VOCALS": "with vocals",
    "MALE_VOCALS": "with male vocals",
    "FEMALE_VOCALS": "with female vocals",
}
EVENTS = {
    "UNIVERSITY_FESTIVAL": "for a university festival",
    "CAMPUS_EVENT": "for a campus event",
    "LOCAL_FESTIVAL": "for a local festival",
    "CORPORATE_EVENT": "for a corporate event",
    "CONCERT": "for a concert",
    "SMALL_VENUE": "for a small cafe performance",
    "WEDDING": "for a wedding",
}
SAMPLES = [
    "energetic fast-tempo electronic music with vocals for a university festival",
    "calm slow-tempo instrumental jazz music for a wedding",
    "pop, rock, or jazz music",
    "grand music",
    "mid-tempo music",
    "instrumental music",
    "R&B or Korean trot music with male vocals",
    "music for a small cafe performance",
]


def join_genres(words):
    if len(words) < 3:
        return " or ".join(words)
    return ", ".join(words[:-1]) + ", or " + words[-1]


def genre_combinations(words, chosen=()):
    for index, word in enumerate(words):
        combination = (*chosen, word)
        yield combination
        if len(combination) < 3:
            yield from genre_combinations(words[index + 1 :], combination)


def rebuild(conditions):
    vocal = conditions["vocal"]
    pieces = [
        conditions["mood"] and conditions["mood"].lower(),
        conditions["tempo"] and TEMPOS[conditions["tempo"]],
        "instrumental" if vocal == "INSTRUMENTAL" else None,
        join_genres([GENRES[genre] for genre in conditions["genres"]]),
        "music",
        VOCALS.get(vocal),
        EVENTS[conditions["event_type"]],
    ]
    assert pieces[0] is None or pieces[0] in MOODS
    return " ".join(piece for piece in pieces if piece)


def test_spring_v1_digest_is_reproduced():
    combinations = list(genre_combinations(list(GENRES.values())))
    assert len(combinations) == len(set(combinations)) == 175
    slots = [
        MOODS,
        list(TEMPOS.values()),
        ["instrumental"],
        [join_genres(combination) for combination in combinations],
        ["music"],
        list(VOCALS.values()),
        list(EVENTS.values()),
    ]
    items = []
    for slot in slots:
        items += [str(len(slot)), *(" " + piece for piece in slot)]
    encoded = "".join(f"{len(item)}:{item};" for item in [*items, *SAMPLES])
    expected = vsi.load_queries()["mapping"]["spring_pinned_v1_output_sha256"]
    assert digest(encoded) == expected
    assert (
        expected == "fe06985eced7883bafe69bb3e0fa6a3c2fc34846ec02c064f447d1742d1289b7"
    )


def test_queries_are_exact_and_rebuilt_from_conditions():
    data = vsi.load_queries()
    rows = []
    for query in data["queries"]:
        c = query["conditions"]
        fields = [query["query_id"], c["event_type"], ",".join(c["genres"])]
        fields += [c[key] or "-" for key in ("mood", "tempo", "vocal")]
        rows.append(" | ".join([*fields, query["text"]]))
        assert query["text_sha256"] == digest(query["text"])
        assert rebuild(c) == query["text"]
    assert rows == QUERY_ROWS
    groups = [query["group"] for query in data["queries"]]
    assert groups == ["current_event_input"] * 3 + ["post_nsu121_extended_input"] * 8
    assert data["mapping"]["commit"] == "2a26e9b2a97cef9269f2ed794c6942227488b43a"
    assert data["mapping"]["mapping_version"] == 1
    assert data["mapping"]["verified_mapping_version"] == 0
    assert data["mapping"]["production_verified"] is False
    assert data["previously_used_in_nsuai_54"] == ["Q07", "Q09"]
    assert data["wording_may_change"] == [
        f"Q{number:02d}" for number in (4, 5, 6, 7, 8, 10, 12)
    ]


def test_v1_queries_file_is_unchanged():
    assert cst.sha(V1_QUERIES) == V1_QUERIES_SHA256


def test_v2_queries_differ_from_v1_only_as_registered():
    v1 = json.loads(V1_QUERIES.read_bytes())
    v2 = json.loads(vsi.QUERIES.read_bytes())
    assert vsi.QUERIES.name == "queries-v2.json"
    assert [query["query_id"] for query in v1["queries"]].count("Q02") == 1
    assert v2["queries"] == [q for q in v1["queries"] if q["query_id"] != "Q02"]
    assert [query["query_id"] for query in v2["queries"]] == QUERY_IDS
    reason = v2["excluded_queries"][0]["reason"]
    assert "this experiment only" in reason
    expected = {
        **v1,
        "pre_registration_version": 2,
        "supersedes": {"file": V1_QUERIES.name, "sha256": V1_QUERIES_SHA256},
        "excluded_queries": [{"query_id": "Q02", "reason": reason}],
        "wording_may_change": [q for q in v1["wording_may_change"] if q != "Q02"],
        "queries": v2["queries"],
    }
    # Compare as JSON text, because Python treats 1, 1.0 and True as equal.
    texts = [json.dumps(data, sort_keys=True) for data in (v2, expected)]
    assert texts[0] == texts[1]


def test_changed_queries_file_rejected(tmp_path):
    path = tmp_path / "queries-v2.json"
    path.write_bytes(vsi.QUERIES.read_bytes().replace(b"pop music", b"pop songs"))
    for wrong in (path, V1_QUERIES):
        with pytest.raises(ValueError, match="queries-v2.json SHA"):
            vsi.load_queries(wrong)


# --- Pre-registered size and limits ----------------------------------------------


def test_v2_size_and_genres_are_fixed():
    assert vsi.SHAPE == (11, 27)
    assert math.prod(vsi.SHAPE) == 297
    assert vsi.TRACKS_PER_GENRE == 3
    # TROT stays in the Spring rules above. Only this experiment leaves it out.
    assert "TROT" in GENRES
    assert vsi.GENRES == tuple(genre for genre in GENRES if genre != "TROT")
    assert len(vsi.GENRES) * vsi.TRACKS_PER_GENRE == vsi.SHAPE[1]


def test_limits_match_the_exact_percentages():
    total = math.prod(vsi.SHAPE)
    in_band, near_tail = Fraction(60, 100), Fraction(5, 100)
    assert vsi.MIN_IN_BAND == math.ceil(in_band * total) == 179
    assert vsi.MAX_NEAR_TAIL == math.floor(near_tail * total) == 14
    assert Fraction(178, total) < in_band <= Fraction(179, total)
    assert Fraction(14, total) <= near_tail < Fraction(15, total)


# --- Synthetic bundle ----------------------------------------------------------


# Shifted rows keep the squared cosines of every track below a total of 1.
GOOD_COSINES = np.array(
    [np.roll(np.linspace(0.13, 0.37, 27), 5 * q // 2) for q in range(11)]
)
LOW_COSINES = GOOD_COSINES - 0.2


def make_track(index, genre):
    return {
        "track_id": f"synthetic-{index:02d}",
        "title": f"Synthetic Title {index}",
        "artist": f"Synthetic Artist {index}",
        "contributors": [],
        "provider": "Synthetic Provider",
        "provider_track_id": f"synthetic-provider-{index}",
        "isrc": None,
        "genre": genre,
        "source_url": f"https://example.invalid/{index}",
        "license_url": "https://example.invalid/license",
        "source_sha256": digest(f"source-{index}"),
        "prepared_sha256": digest(f"prepared-{index}"),
        "identity_review": {
            "result": "no_overlap_found",
            "reviewed_on": "2026-11-30",
            "checked": list(vsi.REVIEW_ITEMS),
            "notes": "synthetic code-test record",
        },
    }


def make_parts(kind, cosines, genres=vsi.GENRES, queries_path=vsi.QUERIES):
    tracks = [make_track(i, genre) for i, genre in enumerate(np.repeat(genres, 3).tolist())]
    queries = json.loads(queries_path.read_bytes())["queries"]
    rows, count = len(queries), len(tracks)
    # Text rows are scaled basis vectors, so audio coordinates are the cosines.
    text = np.zeros((rows, 1024), dtype=np.float32)
    text[np.arange(rows), np.arange(rows)] = 2.5
    audio = np.zeros((count, 1024))
    audio[:, :rows] = cosines.T
    audio[np.arange(count), rows + np.arange(count)] = np.sqrt(
        1 - (cosines**2).sum(axis=0)
    )
    return {
        "manifest": {
            "schema_version": 1,
            "data_kind": kind,
            "segment_rule": vsi.SEGMENT_RULE,
            "tracks": tracks,
        },
        "evidence": {
            "schema_version": 1,
            "data_kind": kind,
            "repository_commit": "0" * 40,
            "queries_sha256": cst.sha(queries_path),
            "audio_profile": copy.deepcopy(vsi.AUDIO_PROFILE),
            "text_profile": copy.deepcopy(vsi.TEXT_PROFILE),
        },
        "audio": {
            "embeddings": audio.astype(np.float32),
            "track_ids": np.array([track["track_id"] for track in tracks]),
            "prepared_sha256": np.array([track["prepared_sha256"] for track in tracks]),
        },
        "text": {
            "embeddings": text,
            "query_ids": np.array([query["query_id"] for query in queries]),
            "text_sha256": np.array([query["text_sha256"] for query in queries]),
        },
    }


def write_bundle(folder, kind="synthetic", cosines=GOOD_COSINES, edit=None, **design):
    """Write a bundle whose hashes match, even after a deliberate edit."""
    parts = make_parts(kind, cosines, **design)
    if edit:
        edit(parts)
    folder.mkdir()
    (folder / "manifest.json").write_text(json.dumps(parts["manifest"]))
    np.savez(folder / "audio-embeddings.npz", **parts["audio"])
    np.savez(folder / "text-embeddings.npz", **parts["text"])
    pins = {name: cst.sha(folder / name) for name in vsi.PINNED_FILES}
    evidence = {"sha256": pins, **parts["evidence"]}
    (folder / "evidence.json").write_text(json.dumps(evidence))
    return folder


def run_cli(bundle, output):
    code = vsi.main(["--bundle", str(bundle), "--output", str(output)])
    return code, json.loads((output / "report.json").read_text(encoding="utf-8"))


# --- Rejections ------------------------------------------------------------------


def track_edit(index=0, **changes):
    return lambda parts: parts["manifest"]["tracks"][index].update(changes)


def review_edit(**changes):
    return lambda parts: parts["manifest"]["tracks"][0]["identity_review"].update(changes)


def copy_field(field):
    def edit(parts):
        tracks = parts["manifest"]["tracks"]
        tracks[1][field] = tracks[0][field]

    return edit


def array_edit(kind, key, change):
    def edit(parts):
        parts[kind][key] = change(parts[kind][key])

    return edit


def set_value(row, column, value):
    def change(array):
        array = array.copy()
        array[row, column] = value
        return array

    return change


def zero_row(array):
    array = array.copy()
    array[0] = 0
    return array


def nested_edit(part, key, **changes):
    return lambda parts: parts[part][key].update(changes)


def drop(part, key):
    return lambda parts: parts[part].pop(key)


REJECTIONS = {
    "missing track": (lambda p: p["manifest"]["tracks"].pop(), "27 tracks"),
    "extra track": (
        lambda p: p["manifest"]["tracks"].append(make_track(99, "POP")),
        "27 tracks",
    ),
    "track not an object": (
        lambda p: p["manifest"]["tracks"].__setitem__(0, "x"),
        "track 0 must be an object",
    ),
    "duplicate track id": (copy_field("track_id"), "Duplicate track_id"),
    "duplicate source": (copy_field("source_sha256"), "Duplicate source_sha256"),
    "duplicate prepared": (copy_field("prepared_sha256"), "Duplicate prepared_sha256"),
    "duplicate provider id": (copy_field("provider_track_id"), "Duplicate provider"),
    "repeated artist": (copy_field("artist"), "Repeated artist"),
    "repeated featured artist": (
        track_edit(1, artist="New Name (feat. Synthetic Artist 0)"),
        "Repeated artist",
    ),
    "repeated contributor": (
        track_edit(1, contributors=["synthetic artist 0"]),
        "Repeated artist",
    ),
    "wrong genre mix": (track_edit(0, genre="BALLAD"), "3 tracks per genre"),
    "one trot track": (track_edit(0, genre="TROT"), "3 tracks per genre"),
    "trot instead of a whole genre": (
        lambda p: [track.update(genre="TROT") for track in p["manifest"]["tracks"][:3]],
        "3 tracks per genre",
    ),
    "unknown genre": (track_edit(0, genre="REGGAE"), "3 tracks per genre"),
    "blank title": (track_edit(title=" "), "title"),
    "missing isrc field": (lambda p: p["manifest"]["tracks"][0].pop("isrc"), "isrc"),
    "bad source hash": (track_edit(source_sha256="ABC"), "source_sha256"),
    "bad prepared hash": (track_edit(prepared_sha256=None), "prepared_sha256"),
    "missing review": (track_edit(identity_review=None), "identity_review"),
    "uncertain review": (review_edit(result="unknown"), "identity_review"),
    "incomplete review": (review_edit(checked=["artist_aliases"]), "identity_review"),
    "bad review date": (review_edit(reviewed_on="today"), "identity_review"),
    "blank review notes": (review_edit(notes=""), "identity_review"),
    "wrong segment": (
        lambda p: p["manifest"].update(segment_rule="first_60_seconds"),
        "segment_rule",
    ),
    "wrong manifest version": (
        lambda p: p["manifest"].update(schema_version=2),
        "schema_version",
    ),
    "data kinds differ": (
        lambda p: p["evidence"].update(data_kind="synthetic"),
        "data_kind",
    ),
    "unknown data kind": (
        lambda p: [p[name].update(data_kind="real") for name in ("manifest", "evidence")],
        "data_kind",
    ),
    "bad commit": (
        lambda p: p["evidence"].update(repository_commit="main"),
        "repository_commit",
    ),
    "wrong query file": (
        lambda p: p["evidence"].update(queries_sha256="0" * 64),
        "queries_sha256",
    ),
    "wrong pin": (
        lambda p: p["evidence"].update(sha256={"manifest.json": "0" * 64}),
        "SHA-256 pins",
    ),
    "wrong checkpoint": (
        nested_edit("evidence", "audio_profile", checkpoint_sha256="0" * 64),
        "audio_profile",
    ),
    "wrong preprocessing": (
        nested_edit("evidence", "audio_profile", preprocessing_version="other"),
        "audio_profile",
    ),
    "wrong text profile": (
        nested_edit("evidence", "text_profile", generation_version="other"),
        "text_profile",
    ),
    "missing array": (drop("audio", "track_ids"), "arrays"),
    "audio count": (array_edit("audio", "embeddings", lambda a: a[:26]), "shape"),
    "text count": (array_edit("text", "embeddings", lambda a: a[:10]), "shape"),
    "audio width": (array_edit("audio", "embeddings", lambda a: a[:, :-1]), "shape"),
    "text dtype": (
        array_edit("text", "embeddings", lambda a: a.astype(np.float64)),
        "float32",
    ),
    "nan": (array_edit("audio", "embeddings", set_value(0, 0, np.nan)), "finite"),
    "infinity": (array_edit("text", "embeddings", set_value(0, 0, np.inf)), "finite"),
    "zero audio": (array_edit("audio", "embeddings", zero_row), "norm"),
    "zero text": (array_edit("text", "embeddings", zero_row), "norm"),
    "audio norm": (array_edit("audio", "embeddings", lambda a: a * 2), "norm"),
    "audio order": (array_edit("audio", "track_ids", lambda a: a[::-1]), "track_ids"),
    "duplicate audio id": (
        array_edit("audio", "track_ids", lambda a: a[[0, 0, *range(2, 27)]]),
        "track_ids",
    ),
    "audio file link": (
        array_edit("audio", "prepared_sha256", lambda a: a[::-1]),
        "prepared_sha256",
    ),
    "text order": (array_edit("text", "query_ids", lambda a: a[::-1]), "query_ids"),
    "text hash": (array_edit("text", "text_sha256", lambda a: a[::-1]), "text_sha256"),
    "pickled array": (
        array_edit("audio", "track_ids", lambda a: a.astype(object)),
        "allow_pickle",
    ),
}


@pytest.mark.parametrize("name", REJECTIONS)
def test_invalid_bundle_is_reported_invalid(tmp_path, capsys, name):
    edit, message = REJECTIONS[name]
    bundle = write_bundle(tmp_path / "bundle", REAL, edit=edit)
    code, report = run_cli(bundle, tmp_path / "out")
    assert code == 1
    assert report["verdict"] == "INVALID"
    assert message in report["accuracy"]["errors"][0]
    assert "reports" not in report and "distribution_gate" not in report
    assert report["v1_adopted"] is False
    assert report["pre_registration_version"] == 2
    assert report["semantic_quality"] == "not_evaluated"
    assert "PASS" not in capsys.readouterr().out
    assert [path.name for path in (tmp_path / "out").iterdir()] == ["report.json"]


V1_DESIGN = {"genres": tuple(GENRES), "queries_path": V1_QUERIES}
V1_COSINES = np.array(
    [np.roll(np.linspace(0.13, 0.37, 30), 5 * q // 2) for q in range(12)]
)


def test_v1_fixture_would_be_valid_under_the_v1_design(tmp_path, monkeypatch):
    # Without this check, the v1 bundle below could be rejected for another reason.
    v1 = json.loads(V1_QUERIES.read_bytes())
    monkeypatch.setattr(vsi, "SHAPE", (12, 30))
    monkeypatch.setattr(vsi, "GENRES", tuple(GENRES))
    monkeypatch.setattr(vsi, "QUERIES_SHA256", V1_QUERIES_SHA256)
    monkeypatch.setattr(vsi, "load_queries", lambda: v1)
    bundle = write_bundle(tmp_path / "bundle", REAL, V1_COSINES, **V1_DESIGN)
    data = vsi.load_bundle(bundle)
    assert data["audio"].shape == (30, 1024) and data["text"].shape == (12, 1024)
    assert sum(track["genre"] == "TROT" for track in data["tracks"]) == 3


def declare_queries(sha256):
    return lambda parts: parts["evidence"].update(queries_sha256=sha256)


V1_BUNDLES = {
    "complete v1 bundle": (V1_COSINES, None, V1_DESIGN, "Wrong queries_sha256"),
    "v2 bundle with the v1 hash": (
        GOOD_COSINES,
        declare_queries(V1_QUERIES_SHA256),
        {},
        "Wrong queries_sha256",
    ),
    "v1 bundle with the v2 hash": (
        V1_COSINES,
        declare_queries(vsi.QUERIES_SHA256),
        V1_DESIGN,
        "Expected exactly 27 tracks",
    ),
}


@pytest.mark.parametrize(
    "kind, verdict", [(REAL, "INVALID"), ("synthetic", "SYNTHETIC_ONLY")]
)
@pytest.mark.parametrize("name", V1_BUNDLES)
def test_v1_input_is_rejected(tmp_path, capsys, name, kind, verdict):
    cosines, edit, design, message = V1_BUNDLES[name]
    bundle = write_bundle(tmp_path / "bundle", kind, cosines, edit, **design)
    code, report = run_cli(bundle, tmp_path / "out")
    assert code == 1
    assert report["verdict"] == verdict
    assert report["accuracy"]["errors"] == [f"ValueError: {message}"]
    assert report["pre_registration_version"] == 2
    assert report["v1_adopted"] is False
    assert report["is_real_validation"] is False
    assert "reports" not in report and "distribution_gate" not in report
    assert "PASS" not in capsys.readouterr().out
    assert [path.name for path in (tmp_path / "out").iterdir()] == ["report.json"]


@pytest.mark.parametrize("name", vsi.PINNED_FILES)
def test_file_changed_after_pinning_rejected(tmp_path, name):
    bundle = write_bundle(tmp_path / "bundle", REAL)
    path = bundle / name
    path.write_bytes(path.read_bytes() + b" ")
    code, report = run_cli(bundle, tmp_path / "out")
    assert code == 1 and report["verdict"] == "INVALID"
    assert f"{name} SHA-256 mismatch" in report["accuracy"]["errors"][0]


@pytest.mark.parametrize("name", [*vsi.PINNED_FILES, "evidence.json"])
def test_missing_file_rejected(tmp_path, name):
    bundle = write_bundle(tmp_path / "bundle", REAL)
    (bundle / name).unlink()
    code, report = run_cli(bundle, tmp_path / "out")
    assert code == 1 and report["verdict"] == "INVALID"
    assert report["accuracy"]["errors"][0].endswith(f": {name}")
    assert bundle.as_posix() not in json.dumps(report)


@pytest.mark.parametrize("content", [b"[]", b"{", b'{"data_kind": NaN}'])
def test_malformed_manifest_rejected(tmp_path, content):
    bundle = write_bundle(tmp_path / "bundle", REAL)
    (bundle / "manifest.json").write_bytes(content)
    code, report = run_cli(bundle, tmp_path / "out")
    assert code == 1 and report["verdict"] == "INVALID"


def test_corrupt_npz_rejected_even_when_pinned(tmp_path):
    bundle = write_bundle(tmp_path / "bundle", REAL)
    (bundle / "audio-embeddings.npz").write_bytes(b"PK\x03\x04broken")
    evidence = json.loads((bundle / "evidence.json").read_text())
    evidence["sha256"]["audio-embeddings.npz"] = cst.sha(bundle / "audio-embeddings.npz")
    (bundle / "evidence.json").write_text(json.dumps(evidence))
    code, report = run_cli(bundle, tmp_path / "out")
    assert code == 1 and report["verdict"] == "INVALID"


ISRC = "KRA381234567"
ISRC_SPELLINGS = [ISRC, "kr-a38-12-34567", " KR A38 12 34567 "]


def set_track_codes(first, second):
    def edit(parts):
        tracks = parts["manifest"]["tracks"]
        tracks[0].update(first)
        tracks[1].update(second)

    return edit


@pytest.mark.parametrize("spelling", ISRC_SPELLINGS)
@pytest.mark.parametrize("field", ["isrc", "provider_track_id"])
def test_same_isrc_on_two_tracks_rejected(tmp_path, spelling, field):
    for index, (first, second) in enumerate(
        [({"isrc": ISRC}, {field: spelling}), ({field: spelling}, {"isrc": ISRC})]
    ):
        edit = set_track_codes(first, second)
        bundle = write_bundle(tmp_path / f"bundle-{index}", REAL, edit=edit)
        with pytest.raises(ValueError, match="Duplicate ISRC"):
            vsi.load_bundle(bundle)


def test_same_isrc_as_provider_id_at_two_providers_rejected(tmp_path):
    edit = set_track_codes(
        {"provider_track_id": ISRC},
        {"provider_track_id": ISRC, "provider": "Another Provider"},
    )
    bundle = write_bundle(tmp_path / "bundle", REAL, edit=edit)
    with pytest.raises(ValueError, match="Duplicate ISRC"):
        vsi.load_bundle(bundle)


@pytest.mark.parametrize("spelling", ISRC_SPELLINGS)
def test_one_track_may_repeat_its_own_isrc(tmp_path, spelling):
    edit = set_track_codes({"isrc": ISRC, "provider_track_id": spelling}, {})
    vsi.load_bundle(write_bundle(tmp_path / "bundle", REAL, edit=edit))


def float32_steps(steps):
    value = np.float32(1)
    for _ in range(abs(steps)):
        value = np.nextafter(value, np.float32(2 if steps > 0 else 0))
    return value


# float32 values step by 2**-23 above 1 and by 2**-24 below it. These are the
# last values inside the 1e-6 limit and the first values outside it.
@pytest.mark.parametrize(
    "steps, accepted", [(8, True), (9, False), (-16, True), (-17, False)]
)
def test_audio_norm_limit_boundary(tmp_path, steps, accepted):
    value = float32_steps(steps)
    assert (abs(float(value) - 1) <= 1e-6) is accepted
    assert 9e-7 < abs(float(value) - 1) < 1.1e-6

    def single_value_row(array):
        # The norm of a row with one nonzero value is exactly that value.
        array = array.copy()
        array[0] = 0
        array[0, 1000] = value
        return array

    edit = array_edit("audio", "embeddings", single_value_row)
    bundle = write_bundle(tmp_path / "bundle", REAL, edit=edit)
    if accepted:
        vsi.load_bundle(bundle)
    else:
        with pytest.raises(ValueError, match="audio: norm must be 1"):
            vsi.load_bundle(bundle)


IMPLEMENTATION = {
    "package_version": text_embedding.CALIBRATION_MSCLAP_PACKAGE_VERSION,
    "source_file_count": text_embedding.CALIBRATION_MSCLAP_SOURCE_FILE_COUNT,
    "source_sha256": text_embedding.CALIBRATION_MSCLAP_SOURCE_SHA256,
    "config_sha256": text_embedding.CALIBRATION_MSCLAP_CONFIG_SHA256,
}
WRONG_IMPLEMENTATION = {
    "package_version": "1.3.2",
    "source_file_count": IMPLEMENTATION["source_file_count"] + 1,
    "source_sha256": "0" * 64,
    "config_sha256": "0" * 64,
}


def test_profiles_pin_the_msclap_implementation():
    for profile in (vsi.AUDIO_PROFILE, vsi.TEXT_PROFILE):
        assert profile["msclap_implementation"] == IMPLEMENTATION


@pytest.mark.parametrize("missing", [False, True])
@pytest.mark.parametrize("field", IMPLEMENTATION)
@pytest.mark.parametrize("profile", ["audio_profile", "text_profile"])
def test_other_msclap_implementation_rejected(tmp_path, profile, field, missing):
    def edit(parts):
        # Setting every field keeps this test independent of the builder.
        implementation = dict(IMPLEMENTATION)
        if missing:
            del implementation[field]
        else:
            implementation[field] = WRONG_IMPLEMENTATION[field]
        parts["evidence"][profile]["msclap_implementation"] = implementation

    bundle = write_bundle(tmp_path / "bundle", REAL, edit=edit)
    with pytest.raises(ValueError, match=f"{profile} does not match"):
        vsi.load_bundle(bundle)


@pytest.mark.parametrize("profile", ["audio_profile", "text_profile"])
def test_missing_msclap_implementation_rejected(tmp_path, profile):
    def edit(parts):
        parts["evidence"][profile].pop("msclap_implementation", None)

    bundle = write_bundle(tmp_path / "bundle", REAL, edit=edit)
    with pytest.raises(ValueError, match=f"{profile} does not match"):
        vsi.load_bundle(bundle)


def copy_first_row(array):
    array = array.copy()
    array[-1] = array[0]
    return array


def copy_first_row_with_negative_zero(array):
    array = copy_first_row(array)
    array[-1][array[-1] == 0] = -0.0
    return array


@pytest.mark.parametrize("change", [copy_first_row, copy_first_row_with_negative_zero])
@pytest.mark.parametrize("kind", ["audio", "text"])
def test_identical_embedding_rows_rejected(tmp_path, kind, change):
    edit = array_edit(kind, "embeddings", change)
    bundle = write_bundle(tmp_path / "bundle", REAL, edit=edit)
    with pytest.raises(ValueError, match=f"{kind}: identical embedding rows"):
        vsi.load_bundle(bundle)


def test_only_exactly_identical_rows_are_rejected(tmp_path):
    def scaled_text(array):
        array = copy_first_row(array)
        array[-1] *= 2
        return array

    def nearly_equal_audio(array):
        array = copy_first_row(array)
        array[-1, 0] = np.nextafter(array[-1, 0], np.float32(1))
        return array

    for kind, change in [("text", scaled_text), ("audio", nearly_equal_audio)]:
        edit = array_edit(kind, "embeddings", change)
        vsi.load_bundle(write_bundle(tmp_path / kind, REAL, edit=edit))


# --- Development-data overlap ------------------------------------------------------


@pytest.mark.parametrize(
    "name, expected",
    [
        (
            "unreal_dm (feat. Admiral Bob, SackJo22)",
            {"unrealdm", "admiralbob", "sackjo22"},
        ),
        ("Mark Neumann (Tigoolio)", {"markneumann", "tigoolio"}),
        (
            "JMHBM (Johnathon M. Horner / Beat Mekanik)",
            {"jmhbm", "johnathonmhorner", "beatmekanik"},
        ),
        ("A One ft. B Two & C Three", {"aone", "btwo", "cthree"}),
        ("A One feat.B Two", {"aone", "btwo"}),
        ("Frank Schröter", {"frankschroter"}),
        ("X-Ray Band", {"xrayband"}),
    ],
)
def test_combined_artist_names_are_split(name, expected):
    assert expected <= vsi.artist_names(name)


def calibration_track(sample_id):
    samples = cst.read_json(cst.INPUT / "manifest.json")["samples"]
    return next(sample for sample in samples if sample["sample_id"] == sample_id)


MANDEVILLE = calibration_track("cal-incompetech-mandeville")


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"source_sha256": MANDEVILLE["source_sha256"]}, "file SHA-256"),
        ({"prepared_sha256": MANDEVILLE["prepared_sha256"]}, "file SHA-256"),
        ({"source_sha256": MANDEVILLE["prepared_sha256"]}, "file SHA-256"),
        ({"provider": " INCOMPETECH", "provider_track_id": "USUAN1100809"}, "provider"),
        ({"isrc": "us-uan-11-00809"}, "ISRC"),
        ({"title": "MANDEVILLE!", "artist": "kevin macleod"}, "title and artist"),
        ({"artist": "Kevin MacLeod"}, "artist"),
        ({"artist": "New Person feat. Admiral Bob"}, "artist"),
        ({"artist": "SackJo22 & New Person"}, "artist"),
        ({"artist": "Tigoolio"}, "artist"),
        ({"artist": "Beat Mekanik"}, "artist"),
        ({"contributors": ["Scott Buckley"]}, "artist"),
        ({"title": "Cipher", "artist": "Kevin MacLeod"}, "title and artist"),
        ({"title": "Funkorama", "artist": "Kevin MacLeod"}, "title and artist"),
        ({"isrc": "USUAN1100844"}, "ISRC"),
        ({"isrc": "USUAN1100474"}, "ISRC"),
        ({"provider_track_id": "USUAN1100844"}, "ISRC"),
        ({"provider_track_id": "USUAN1100474"}, "ISRC"),
    ],
)
def test_development_overlap_rejected(tmp_path, changes, message):
    bundle = write_bundle(tmp_path / "bundle", REAL, edit=track_edit(**changes))
    with pytest.raises(ValueError, match=f"Development data overlap.*{message}"):
        vsi.load_bundle(bundle)


def test_every_calibration_track_is_rejected_by_each_identity():
    reference = vsi.development_identities()
    samples = cst.read_json(cst.INPUT / "manifest.json")["samples"]
    assert len(samples) == 50
    for sample in samples:
        track = make_track(0, "POP")
        for field in ("title", "artist", "provider", "provider_track_id"):
            track[field] = sample[field]
        for field in ("source_sha256", "prepared_sha256"):
            track[field] = sample[field]
        kinds = vsi.overlap_kinds(track, reference)
        assert {"file SHA-256", "provider ID", "title and artist", "artist"} <= kinds
    assert vsi.overlap_kinds(make_track(0, "POP"), reference) == set()


# --- Metrics at the new shapes ------------------------------------------------------


@pytest.mark.parametrize("rows", [11, 3, 8])
def test_reused_metrics_are_correct_at_each_shape(configs, rows):
    raw = GOOD_COSINES[:rows]
    scores, metrics = vsi.analyze(raw, configs)
    for name, values in scores.items():
        result = metrics[name]
        assert values.shape == (rows, 27)
        assert sum(result["histogram_counts_10point"]) == rows * 27
        assert len(result["query_statistics"]) == rows
        assert result["ranking_inversions"] == 0 and result["subset_invariant"]
        assert result["domain_check"]["monotonic_violations"] == 0
        order = np.sort(values, axis=1)[:, ::-1]
        assert result["top1_minus_top5"] == (order[:, 0] - order[:, 4]).tolist()
        assert result["comparisons"] == rows * 27
        for digits, precision in [(None, "exact"), (1, "one_decimal"), (0, "integer")]:
            rounded = values if digits is None else np.round(values, digits)
            pairs = sum(
                int((row[:, None] == row[None, :]).sum() - 27) // 2 for row in rounded
            )
            detail = result["precision"][precision]
            assert detail["pairs_per_query"] == 351
            assert detail["tied_pairs"] == pairs
            assert detail["total_pairs"] == rows * 351
            assert detail["tie_rate"] == pairs / (rows * 351)
        assert len(result["query_distributions"]) == rows
        for key in ("in_band_count", "near_tail_count", "zero_count", "hundred_count"):
            total = sum(query[key] for query in result["query_distributions"])
            assert total == result[key]


@pytest.mark.parametrize(
    "score, in_band, near_tail",
    [
        (0.0, 0, 1),
        (1.0, 0, 1),
        (np.nextafter(1, 2), 0, 0),
        (np.nextafter(10, 0), 0, 0),
        (10.0, 1, 0),
        (np.nextafter(10, 11), 1, 0),
        (np.nextafter(90, 0), 1, 0),
        (90.0, 1, 0),
        (np.nextafter(90, 91), 0, 0),
        (np.nextafter(99, 0), 0, 0),
        (99.0, 0, 1),
        (100.0, 0, 1),
    ],
)
def test_band_edges_are_inclusive_and_unrounded(score, in_band, near_tail):
    counts = vsi.band_counts(np.array([score]))
    assert counts == {"in_band_count": in_band, "near_tail_count": near_tail}


@pytest.mark.parametrize("count, passed", [(178, False), (179, True), (180, True)])
def test_in_band_gate_boundary(count, passed):
    scores = np.full(297, 95.0)
    scores[:count] = 50
    counts = vsi.band_counts(scores)
    assert counts == {"in_band_count": count, "near_tail_count": 0}
    assert vsi.distribution_gate(**counts, sigmoid_ties=0, baseline_ties=0) == {
        "in_band": passed,
        "near_tail": True,
        "one_decimal_ties": True,
    }


@pytest.mark.parametrize("count, passed", [(13, True), (14, True), (15, False)])
def test_near_tail_gate_boundary(count, passed):
    scores = np.full(297, 50.0)
    scores[: count // 2] = 1
    scores[count // 2 : count] = 99
    counts = vsi.band_counts(scores)
    assert counts == {"in_band_count": 297 - count, "near_tail_count": count}
    gate = vsi.distribution_gate(**counts, sigmoid_ties=0, baseline_ties=0)
    assert gate["near_tail"] is passed and gate["in_band"]


@pytest.mark.parametrize("ties, passed", [(9, True), (10, True), (11, False)])
def test_tie_gate_boundary(ties, passed):
    gate = vsi.distribution_gate(
        in_band_count=297, near_tail_count=0, sigmoid_ties=ties, baseline_ties=10
    )
    assert gate["one_decimal_ties"] is passed


@pytest.mark.parametrize("failed", ["in_band", "near_tail", "one_decimal_ties"])
def test_each_distribution_failure_alone_is_hold(failed):
    gate = {"in_band": True, "near_tail": True, "one_decimal_ties": True}
    assert vsi.decide(REAL, [], gate) == "DISTRIBUTION_PASS"
    gate[failed] = False
    assert vsi.decide(REAL, [], gate) == "HOLD"
    assert vsi.decide(REAL, ["broken"], gate) == "INVALID"
    assert vsi.decide("synthetic", [], gate) == "SYNTHETIC_ONLY"


@pytest.mark.parametrize("kind", [None, "real", ""])
def test_unknown_kind_is_never_accepted(kind):
    gate = {"in_band": True, "near_tail": True, "one_decimal_ties": True}
    assert vsi.decide(kind, [], gate) == "INVALID"


# --- Accuracy checks and separation ---------------------------------------------------


def assess(configs, cosines=GOOD_COSINES, kind=REAL, independent=True):
    return vsi.assess(cosines, configs, kind, independent)


def test_gate_uses_all_297_and_groups_are_only_reported(configs):
    scores, result = assess(configs)
    reports = result["reports"]
    sizes = {name: r["metrics"]["sigmoid"]["comparisons"] for name, r in reports.items()}
    assert sizes == {
        "all": 297,
        "current_event_input": 81,
        "post_nsu121_extended_input": 216,
    }
    criteria = result["distribution_gate"]["criteria"]
    assert criteria["comparisons"] == 297
    # 216 was the v1 limit. In v2 it is only the size of the extended group.
    assert criteria["min_in_band_count"] == 179
    assert criteria["max_near_tail_count"] == 14
    pairs = {
        name: report["metrics"]["sigmoid"]["precision"]["one_decimal"]["total_pairs"]
        for name, report in reports.items()
    }
    assert pairs == {
        "all": 3861,
        "current_event_input": 3 * 351,
        "post_nsu121_extended_input": 8 * 351,
    }
    for name in configs:
        for key in ("in_band_count", "near_tail_count"):
            parts = [reports[group]["metrics"][name][key] for group in vsi.GROUPS]
            assert sum(parts) == reports["all"]["metrics"][name][key]
    # A current-input group with no in-band score cannot fail a passing total.
    mixed = GOOD_COSINES.copy()
    mixed[:3] = np.linspace(0.06, 0.10, 27)
    _, result = assess(configs, mixed)
    current = result["reports"]["current_event_input"]["metrics"]["sigmoid"]
    assert current["in_band_count"] == 0
    assert result["distribution_gate"]["observed"]["in_band_count"] == 216
    assert result["distribution_gate"]["checks"]["in_band"] is True


def test_reports_name_the_query_of_every_row(configs):
    cosines = GOOD_COSINES + 0.001 * np.arange(11)[:, None]
    _, result = assess(configs, cosines)
    ids = [f"Q{number:02d}" for number in (1, *range(3, 13))]
    expected = {
        "all": ids,
        "current_event_input": ids[:3],
        "post_nsu121_extended_input": ids[3:],
    }
    assert {n: r["query_ids"] for n, r in result["reports"].items()} == expected
    for report in result["reports"].values():
        for name, metrics in report["metrics"].items():
            rows = [ids.index(query_id) for query_id in report["query_ids"]]
            scores = cst.transform(cosines, configs[name])[rows]
            means = [row["mean"] for row in metrics["query_distributions"]]
            assert means == pytest.approx([row.mean() for row in scores], abs=1e-9)
            assert len(set(means)) == len(rows)


def count_tied_pairs(scores, digits):
    """Count pairs one by one, without the code under test or np.round."""
    total = 0
    for row in scores.tolist():
        shown = row if digits is None else [f"{score:.{digits}f}" for score in row]
        for first in range(27):
            total += sum(shown[first] == other for other in shown[first + 1 :])
    return total


# Steps are 0.0825 (observed) and 0.1225 (hold) baseline points. In the first,
# each row repeats its first value, so baseline also has exact ties. In the
# second, the Sigmoid is flatter than baseline: some of its scores tie at one
# decimal, but no baseline scores do.
OBSERVED_TIES = 0.2001001 + 0.00033 * np.arange(27.0)
OBSERVED_TIES[26] = OBSERVED_TIES[0]
OBSERVED_TIES = OBSERVED_TIES + 0.000013 * np.arange(11)[:, None]
HOLD_TIES = (
    0.3685001 + 0.00049 * np.arange(27.0) + 0.000007 * np.arange(11)[:, None]
)


@pytest.mark.parametrize(
    "cosines, verdict", [(OBSERVED_TIES, "DISTRIBUTION_PASS"), (HOLD_TIES, "HOLD")]
)
def test_tie_gate_compares_sigmoid_and_baseline_at_one_decimal(
    configs, cosines, verdict
):
    scores = {name: cst.transform(cosines, config) for name, config in configs.items()}
    for values in scores.values():
        # Far from rounding edges, so the last bits of np.exp cannot matter.
        assert np.abs((10 * values) % 1 - 0.5).min() > 1e-6
        assert np.abs(values % 1 - 0.5).min() > 1e-6
    ties = {name: count_tied_pairs(values, 1) for name, values in scores.items()}
    baseline = scores["baseline"]
    others = [ties[name] for name in ties if name != "baseline"]
    if verdict == "HOLD":
        assert ties["baseline"] < ties["sigmoid"]
        # Either wrong source would wrongly pass.
        assert ties["sigmoid"] <= count_tied_pairs(baseline, 0)
        assert ties["sigmoid"] <= ties["theoretical_linear"]
        assert ties["sigmoid"] not in {
            count_tied_pairs(scores["sigmoid"], digits) for digits in (None, 0)
        }
    else:
        exact, integer = (count_tied_pairs(baseline, digits) for digits in (None, 0))
        assert 0 < exact < ties["baseline"] < integer
        assert ties["baseline"] not in others

    _, result = assess(configs, cosines)
    observed = result["distribution_gate"]["observed"]
    assert observed["baseline_ties"] == ties["baseline"]
    assert observed["sigmoid_ties"] == ties["sigmoid"]
    detail = result["reports"]["all"]["metrics"]["baseline"]["precision"]["one_decimal"]
    assert detail["total_pairs"] == 11 * 351 == 3861
    assert result["distribution_gate"]["checks"] == {
        "in_band": True,
        "near_tail": True,
        "one_decimal_ties": verdict == "DISTRIBUTION_PASS",
    }
    assert result["verdict"] == verdict


def test_integer_ties_do_not_change_the_verdict(configs):
    cosines = np.tile(np.linspace(0.34, 0.383, 27), (11, 1))
    _, result = assess(configs, cosines)
    metrics = result["reports"]["all"]["metrics"]
    integer = {n: m["precision"]["integer"]["tied_pairs"] for n, m in metrics.items()}
    assert integer["sigmoid"] > integer["baseline"]
    assert result["verdict"] == "DISTRIBUTION_PASS"


def test_candidate_subset_and_order_do_not_change_scores(configs):
    parts = make_parts("synthetic", GOOD_COSINES)
    audio, text = parts["audio"]["embeddings"], parts["text"]["embeddings"]
    raw = cst.reference_cosines(audio, text)[0]
    scores = {name: cst.transform(raw, config) for name, config in configs.items()}
    assert vsi.candidate_independent(audio, text, configs, raw, scores)
    changed = copy.deepcopy(scores)
    changed["sigmoid"][0, 0] += 1
    assert not vsi.candidate_independent(audio, text, configs, raw, changed)
    raw[0, 0] += 1e-9
    assert not vsi.candidate_independent(audio, text, configs, raw, scores)


def test_broken_candidate_independence_is_invalid(configs):
    _, result = assess(configs, independent=False)
    assert result["verdict"] == "INVALID"
    assert "candidate independence" in result["accuracy"]["errors"][0]


def run_with_broken_transform(monkeypatch, tmp_path, broken):
    original = cst.transform

    def patched(raw, config):
        values = original(raw, config)
        return broken(values) if config["kind"] == "sigmoid" else values

    monkeypatch.setattr(cst, "transform", patched)
    monkeypatch.setattr(vsi, "transform", patched)
    bundle = write_bundle(tmp_path / "bundle", REAL)
    code, report = run_cli(bundle, tmp_path / "out")
    assert code == 1 and report["verdict"] == "INVALID"
    assert "reports" not in report and "distribution_gate" not in report
    return " ".join(report["accuracy"]["errors"])


def test_decreasing_transform_is_invalid(monkeypatch, tmp_path):
    errors = run_with_broken_transform(monkeypatch, tmp_path, lambda v: 100 - v)
    assert "sigmoid: monotonicity" in errors
    assert "sigmoid: ranking inversions" in errors


def test_candidate_relative_transform_is_invalid(monkeypatch, tmp_path):
    def relative(values):
        return 100 * values / values.max()

    errors = run_with_broken_transform(monkeypatch, tmp_path, relative)
    assert "candidate independence" in errors


def test_non_finite_score_is_invalid(configs):
    _, metrics = vsi.analyze(GOOD_COSINES, configs)
    scores = {name: cst.transform(GOOD_COSINES, c) for name, c in configs.items()}
    assert vsi.accuracy_errors(GOOD_COSINES, scores, metrics, configs, True) == []
    for value in (np.nan, -0.1, 100.1):
        changed = copy.deepcopy(scores)
        changed["sigmoid"][0, 0] = value
        errors = vsi.accuracy_errors(GOOD_COSINES, changed, metrics, configs, True)
        assert errors == ["sigmoid: scores must be finite and within 0-100"]


@pytest.mark.parametrize("key", ["monotonicity", "inversion"])
def test_each_metric_violation_alone_is_invalid(configs, key):
    scores, metrics = vsi.analyze(GOOD_COSINES, configs)
    if key == "monotonicity":
        metrics["sigmoid"]["domain_check"]["monotonic_violations"] = 1
    else:
        metrics["sigmoid"]["ranking_inversions"] = 1
    errors = vsi.accuracy_errors(GOOD_COSINES, scores, metrics, configs, True)
    assert len(errors) == 1 and vsi.decide(REAL, errors, {}) == "INVALID"


@pytest.mark.parametrize("key", ["midpoint", "slope"])
def test_one_ulp_parameter_change_is_invalid(configs, key):
    changed = copy.deepcopy(configs)
    changed["sigmoid"][key] = float(np.nextafter(changed["sigmoid"][key], 1))
    _, result = assess(changed)
    assert result["verdict"] == "INVALID"
    assert "frozen parameters" in result["accuracy"]["errors"][0]


@pytest.mark.parametrize(
    "cosines",
    [
        GOOD_COSINES[:, :26],
        GOOD_COSINES[:10],
        V1_COSINES,
        np.where(GOOD_COSINES == GOOD_COSINES[0, 0], np.nan, GOOD_COSINES),
        np.where(GOOD_COSINES == GOOD_COSINES[0, 0], 1.1, GOOD_COSINES),
    ],
)
def test_incomplete_or_invalid_cosines_rejected(configs, cosines):
    with pytest.raises(ValueError):
        assess(configs, cosines)


def test_calibration_reference_never_changes_the_result(monkeypatch, tmp_path):
    bundle = write_bundle(tmp_path / "bundle", REAL)
    _, before = run_cli(bundle, tmp_path / "before")
    raw, *rest = cst.load_evidence()
    monkeypatch.setattr(vsi, "load_evidence", lambda: (np.full_like(raw, 0.9), *rest))
    _, after = run_cli(bundle, tmp_path / "after")
    assert before["calibration_reference"] != after["calibration_reference"]
    assert before["calibration_reference"]["raw_cosine"]["count"] == 800
    for key in ("verdict", "accuracy", "distribution_gate", "reports", "parameters"):
        assert before[key] == after[key]
    assert before["reports"]["all"]["raw_cosine"]["count"] == 297


def independent_summary(values):
    """Mean, standard deviation and quantiles without NumPy statistics."""
    values = sorted(values.ravel().tolist())

    def quantile(percent):
        position = (len(values) - 1) * percent / 100
        low = math.floor(position)
        high = min(low + 1, len(values) - 1)
        return values[low] + (position - low) * (values[high] - values[low])

    return [
        statistics.fmean(values),
        statistics.pstdev(values),
        *(quantile(percent) for percent in (0, 5, 25, 50, 75, 95, 100)),
    ]


def test_calibration_difference_is_validation_minus_calibration(configs):
    raw = GOOD_COSINES
    # Lower and narrower than raw, so every raw difference must be positive.
    calibration_raw = 0.04 + 0.5 * raw[:, :25]
    scores = {name: cst.transform(raw, config) for name, config in configs.items()}
    reference = vsi.calibration_reference(raw, scores, calibration_raw, configs)
    result = reference["validation_minus_calibration"]
    pairs = {"raw_cosine": (result["raw_cosine"], raw, calibration_raw)}
    for name, config in configs.items():
        old = cst.transform(calibration_raw, config)
        pairs[name] = (result["scores"][name], scores[name], old)
    assert set(result["scores"]) == set(configs)
    for name, (actual, new, old) in pairs.items():
        quantiles = actual["quantiles_percent"]
        assert list(quantiles) == ["0", "5", "25", "50", "75", "95", "100"]
        numbers = [actual["mean"], actual["population_std"], *quantiles.values()]
        new, old = independent_summary(new), independent_summary(old)
        expected = [a - b for a, b in zip(new, old)]
        assert numbers == pytest.approx(expected, abs=1e-9)
        if name in ("raw_cosine", "sigmoid"):
            assert min(numbers) > 0


# --- CLI ---------------------------------------------------------------------------


@pytest.fixture
def no_fitting(monkeypatch):
    def forbidden(*_):
        raise AssertionError("refitting is forbidden")

    monkeypatch.setattr(cst, "fit_candidates", forbidden)


@pytest.mark.parametrize(
    "kind, cosines, verdict",
    [
        ("synthetic", GOOD_COSINES, "SYNTHETIC_ONLY"),
        ("synthetic", LOW_COSINES, "SYNTHETIC_ONLY"),
        (REAL, GOOD_COSINES, "DISTRIBUTION_PASS"),
        (REAL, LOW_COSINES, "HOLD"),
    ],
)
def test_cli_end_to_end(tmp_path, capsys, no_fitting, kind, cosines, verdict):
    # REAL only exercises the verdict branch. These vectors are still synthetic.
    bundle = write_bundle(tmp_path / "bundle", kind, cosines)
    code, report = run_cli(bundle, tmp_path / "out")
    printed = json.loads(capsys.readouterr().out)
    assert code == 0 and report["verdict"] == printed["verdict"] == verdict
    assert report["accuracy"]["errors"] == []
    passed = all(report["distribution_gate"]["checks"].values())
    assert passed is (cosines is GOOD_COSINES)
    assert report["is_real_validation"] is (kind == REAL)
    assert report["v1_adopted"] is False
    assert report["pre_registration_version"] == 2
    assert report["input_sha256"]["queries-v2.json"] == cst.sha(vsi.QUERIES)
    assert "queries.json" not in report["input_sha256"]
    assert report["semantic_quality"] == "not_evaluated"
    assert report["parameters"] == vsi.load_parameters()
    with (tmp_path / "out/scores.csv").open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == len({(r["query_id"], r["track_id"]) for r in rows}) == 297
    assert list(rows[0]) == [
        "query_id",
        "group",
        "track_id",
        "raw_cosine",
        "raw_rank",
        *vsi.load_parameters(),
    ]
    assert [row["query_id"] for row in rows[::27]] == QUERY_IDS
    groups = [row["group"] for row in rows]
    assert groups == ["current_event_input"] * 81 + ["post_nsu121_extended_input"] * 216
    for start in range(0, 297, 27):
        block = rows[start : start + 27]
        assert len({row["query_id"] for row in block}) == 1
        assert [int(row["raw_rank"]) for row in block] == list(range(1, 28))
        values = [float(row["raw_cosine"]) for row in block]
        assert values == sorted(values, reverse=True)


def test_rank_follows_raw_cosine_when_display_scores_tie(tmp_path):
    # Every value is above 0.4, so the baseline score is always 100.
    cosines = np.full((11, 27), 0.01)
    cosines[0] = np.linspace(0.41, 0.6, 27)
    bundle = write_bundle(tmp_path / "bundle", cosines=cosines)
    run_cli(bundle, tmp_path / "out")
    with (tmp_path / "out/scores.csv").open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))[:27]
    assert {float(row["baseline"]) for row in rows} == {100.0}
    assert [row["track_id"] for row in rows] == [
        f"synthetic-{index:02d}" for index in reversed(range(27))
    ]


def test_rejected_synthetic_bundle_is_still_labelled_synthetic(tmp_path):
    edit = track_edit(artist="Kevin MacLeod")
    bundle = write_bundle(tmp_path / "bundle", edit=edit)
    code, report = run_cli(bundle, tmp_path / "out")
    assert code == 1 and report["verdict"] == "SYNTHETIC_ONLY"
    assert report["is_real_validation"] is False
    assert "overlap" in report["accuracy"]["errors"][0]


def test_unsafe_output_locations_refused(tmp_path):
    bundle = write_bundle(tmp_path / "parent-bundle")
    before = sorted(tmp_path.rglob("*"))
    unsafe = [
        bundle,
        bundle / "out",
        bundle.parent,
        bundle / "missing" / ".." / "out",
        *(folder / "new-result" for folder in vsi.EVIDENCE_DIRS),
        *vsi.EVIDENCE_DIRS,
        vsi.EVIDENCE_DIRS[0].parent / "elsewhere" / ".." / vsi.EVIDENCE_DIRS[0].name / "x",
    ]
    for output in unsafe:
        with pytest.raises(ValueError, match="Unsafe output"):
            vsi.prepare_output(output, bundle)
        assert vsi.main(["--bundle", str(bundle), "--output", str(output)]) == 2
    assert sorted(tmp_path.rglob("*")) == before
    assert {folder.name for folder in vsi.EVIDENCE_DIRS} == {
        "audio-similarity-calibration",
        "similarity-transform-comparison",
        "canonical-keyphrase-comparison",
    }


def test_linked_output_locations_refused(tmp_path):
    bundle = write_bundle(tmp_path / "bundle")
    for index, target in enumerate([bundle, vsi.EVIDENCE_DIRS[0]]):
        link = tmp_path / f"link-{index}"
        try:
            os.symlink(target, link, target_is_directory=True)
        except OSError as error:
            pytest.skip(f"This OS cannot create symbolic links: {error}")
        for output in (link, link / "out"):
            with pytest.raises(ValueError, match="Unsafe output"):
                vsi.prepare_output(output, bundle)


def test_existing_results_are_not_overwritten(tmp_path):
    bundle = write_bundle(tmp_path / "bundle")
    output = tmp_path / "out"
    output.mkdir()
    (output / "report.json").write_text("keep")
    assert vsi.main(["--bundle", str(bundle), "--output", str(output)]) == 2
    assert (output / "report.json").read_text() == "keep"
    assert len(list(output.iterdir())) == 1


def test_missing_plot_library_is_reported(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "matplotlib", None)
    bundle = write_bundle(tmp_path / "bundle")
    code, report = run_cli(bundle, tmp_path / "out")
    assert code == 0
    assert report["plots"] == "not_generated_matplotlib_unavailable"
    assert not list((tmp_path / "out").glob("*.png"))


@pytest.mark.parametrize("all_zero", [True, False])
def test_share_and_tie_plots_start_at_zero(tmp_path, monkeypatch, configs, all_zero):
    pytest.importorskip("matplotlib")
    from matplotlib.figure import Figure

    raw = np.array([np.roll(np.linspace(-0.05, 0.6, 27), q) for q in range(11)])
    scores, metrics = vsi.analyze(raw, configs)
    if all_zero:
        for result in metrics.values():
            for key in ("le_one_count", "ge_99_count", "zero_count", "hundred_count"):
                result[key] = 0
            for detail in result["precision"].values():
                detail["tie_rate"] = 0.0

    charts = {}

    def capture_axes(figure, path, **kwargs):
        if path.name.startswith(("05_", "06_")):
            # Measure the final layout, when the chart would be saved.
            figure.set_dpi(kwargs["dpi"])
            figure.canvas.draw()
            (ax,) = figure.axes
            charts[path.name] = {
                "ylim": ax.get_ylim(),
                "heights": [float(bar.get_height()) for bar in ax.patches],
                "labels": [text.get_text() for text in ax.texts if text.get_visible()],
                "area": ax.get_window_extent(),
                "boxes": [text.get_window_extent() for text in ax.texts],
            }

    monkeypatch.setattr(Figure, "savefig", capture_axes)
    vsi.plot_results(tmp_path, "synthetic", raw, scores, metrics, raw, configs)
    lower_limits = {name: chart["ylim"][0] for name, chart in charts.items()}
    assert lower_limits == {"05_tail_shares.png": 0, "06_tie_rates.png": 0}
    for name, digits, count in [
        ("05_tail_shares.png", 1, 20),
        ("06_tie_rates.png", 2, 15),
    ]:
        chart, heights = charts[name], charts[name]["heights"]
        assert len(heights) == count
        assert (max(heights) == 0) == all_zero
        assert max(heights) < chart["ylim"][1] <= 100
        assert chart["labels"] == [f"{height:.{digits}f}" for height in heights]
        area = chart["area"]
        for box in chart["boxes"]:
            assert area.x0 <= box.x0 < box.x1 <= area.x1
            assert area.y0 <= box.y0 < box.y1 <= area.y1


@pytest.mark.parametrize(
    "rows, tracks, total, pairs",
    # The first size is the real one. The others catch text with fixed numbers.
    [(11, 27, 297, 3861), (3, 20, 60, 570), (7, 9, 63, 252)],
)
def test_plot_text_shows_the_actual_counts(
    tmp_path, monkeypatch, configs, rows, tracks, total, pairs
):
    pytest.importorskip("matplotlib")
    from matplotlib.figure import Figure
    from matplotlib.text import Text

    raw = np.array([np.roll(np.linspace(-0.05, 0.6, tracks), q) for q in range(rows)])
    scores, metrics = vsi.analyze(raw, configs)
    calibration_raw = cst.load_evidence()[0]
    texts = {}

    def capture_text(figure, path, **_):
        texts[path.name] = [item.get_text() for item in figure.findobj(Text)]

    monkeypatch.setattr(Figure, "savefig", capture_text)
    saved = vsi.plot_results(
        tmp_path, "synthetic", raw, scores, metrics, calibration_raw, configs
    )
    assert list(texts) == saved and len(saved) == 6
    size = f"{rows} queries x {tracks} tracks = {total} repeated, non-independent"
    for name in saved:
        assert sum(text.startswith(size) for text in texts[name]) == 1
    assert "calibration reference (n=800)" in texts["01_raw_cosine.png"]
    assert f"synthetic (n={total})" in texts["01_raw_cosine.png"]
    title = f"Score distribution by query ({tracks} tracks each)"
    assert any(text.endswith(title) for text in texts["04_query_boxplots.png"])
    assert f"Share of {total} comparisons (%)" in texts["05_tail_shares.png"]
    label = f"Tied pairs (% of {pairs} within-query pairs)"
    assert label in texts["06_tie_rates.png"]


def test_six_plots_are_written_and_labelled_synthetic(tmp_path):
    pytest.importorskip("matplotlib")
    image = pytest.importorskip("PIL.Image")
    bundle = write_bundle(tmp_path / "bundle")
    _, report = run_cli(bundle, tmp_path / "out")
    names = sorted(path.name for path in (tmp_path / "out").glob("*.png"))
    assert report["plots"] == names and len(names) == 6
    for name in names:
        with image.open(tmp_path / "out" / name) as picture:
            assert picture.info["Description"].startswith("SYNTHETIC DATA")
