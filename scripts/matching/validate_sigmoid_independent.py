"""Offline, pre-registered check of the frozen display transforms on new data.

It never fits parameters, loads a model, decodes audio or uses the network.
The result covers the score distribution only, not v1 adoption or semantic quality.
It only accepts pre-registration version 2. That number is the experiment design,
not a version of the similarity transform, resultVersion or the Spring mapping.
"""

import argparse
import csv
import hashlib
import io
import json
import platform
import re
import sys
import unicodedata
import zipfile
from collections import Counter
from datetime import date
from pathlib import Path

import numpy as np

from app.embedding.audio_embedding import PREPROCESSING_VERSION
from app.embedding.text_embedding import (
    CALIBRATION_CHECKPOINT_REVISION,
    CALIBRATION_CHECKPOINT_SHA256,
    CALIBRATION_MSCLAP_CONFIG_SHA256,
    CALIBRATION_MSCLAP_PACKAGE_VERSION,
    CALIBRATION_MSCLAP_SOURCE_FILE_COUNT,
    CALIBRATION_MSCLAP_SOURCE_SHA256,
    GENERATION_PROFILE,
    GENERATION_VERSION,
    MODEL_VERSION,
    TEXT_EMBEDDING_DIMENSION,
)
from scripts.matching.compare_similarity_transforms import (
    INPUT,
    OUTPUT,
    ROOT,
    checked,
    compare,
    load_evidence,
    reference_cosines,
    sha,
    transform,
)
from scripts.matching.strict_json import parse_json_bytes

# Frozen inputs. Changing any of them needs a new pre-registration.
COMPARISON = OUTPUT / "comparison.json"
COMPARISON_SHA256 = "0475b3cafbe779b16e6fa2572fcb41a13db753179d8917fb652e1108ba744b16"
SIGMOID = {
    "kind": "sigmoid",
    "midpoint": 0.25044742710888385,
    "slope": 16.433160890404157,
}
QUERIES = ROOT / "docs/experiments/sigmoid-independent-validation/queries-v2.json"
QUERIES_SHA256 = "7a108b0c2d11fe06b7493e3b0401c1bbb011bfdefd18be5921340455567249b9"
CALIBRATION_MANIFEST_SHA256 = (
    "c0e7b1dd2b21e4ece097b3230b0ebecf1c3739c4a92df169dd18b7b5edc87e5e"
)
EVIDENCE_DIRS = (INPUT, OUTPUT, OUTPUT.parent / "canonical-keyphrase-comparison")
# These NSUAI-54 tracks are not in the calibration manifest.
EXTRA_DEVELOPMENT_TRACKS = (
    {"title": "Cipher", "artist": "Kevin MacLeod", "isrc": "USUAN1100844"},
    {"title": "Funkorama", "artist": "Kevin MacLeod", "isrc": "USUAN1100474"},
)

# Pre-registration v2 pilot criteria, as integer counts over all 297 comparisons.
SHAPE = (11, 27)
TRACKS_PER_GENRE = 3
MIN_IN_BAND = 179  # 10 <= score <= 90, at least 60%
MAX_NEAR_TAIL = 14  # score <= 1 or score >= 99, at most 5%

GENRES = (
    "POP",
    "BALLAD",
    "ROCK",
    "HIPHOP",
    "RNB_SOUL",
    "JAZZ",
    "ELECTRONIC",
    "ACOUSTIC",
    "CLASSICAL",
)
GROUPS = ("current_event_input", "post_nsu121_extended_input")
DATA_KINDS = ("independent_real", "synthetic")
SEGMENT_RULE = "center_exact_60_seconds_model_uses_first_56_seconds"
REVIEW_ITEMS = (
    "artist_aliases",
    "shared_contributors",
    "remix_and_sample_sources",
    "ai_generation_evidence",
)
TRACK_FIELDS = {
    "track_id",
    "title",
    "artist",
    "contributors",
    "provider",
    "provider_track_id",
    "isrc",
    "genre",
    "source_url",
    "license_url",
    "source_sha256",
    "prepared_sha256",
    "identity_review",
}
MODEL_IDENTITY = {
    "model": "MSCLAP",
    "model_version": MODEL_VERSION,
    "checkpoint_revision": CALIBRATION_CHECKPOINT_REVISION,
    "checkpoint_sha256": CALIBRATION_CHECKPOINT_SHA256,
    "msclap_implementation": {
        "package_version": CALIBRATION_MSCLAP_PACKAGE_VERSION,
        "source_file_count": CALIBRATION_MSCLAP_SOURCE_FILE_COUNT,
        "source_sha256": CALIBRATION_MSCLAP_SOURCE_SHA256,
        "config_sha256": CALIBRATION_MSCLAP_CONFIG_SHA256,
    },
}
AUDIO_PROFILE = {**MODEL_IDENTITY, "preprocessing_version": PREPROCESSING_VERSION}
TEXT_PROFILE = {
    **MODEL_IDENTITY,
    "generation_version": GENERATION_VERSION,
    "embedding_generation_profile": GENERATION_PROFILE,
}
PINNED_FILES = ("manifest.json", "audio-embeddings.npz", "text-embeddings.npz")
# Everything a damaged or malformed bundle can raise while it is being read.
INPUT_ERRORS = (
    ValueError,
    OSError,
    KeyError,
    TypeError,
    AttributeError,
    EOFError,
    zipfile.BadZipFile,
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def is_text(value):
    return isinstance(value, str) and bool(value.strip())


def is_hex(value, length=64):
    return isinstance(value, str) and bool(re.fullmatch(f"[0-9a-f]{{{length}}}", value))


def load_parameters(path=COMPARISON):
    data = Path(path).read_bytes()
    require(
        hashlib.sha256(data).hexdigest() == COMPARISON_SHA256,
        "comparison.json SHA-256 mismatch",
    )
    parameters = parse_json_bytes(data, "comparison", path)["parameters"]
    require(parameters["sigmoid"] == SIGMOID, "Frozen sigmoid parameters changed")
    return parameters


def load_queries(path=QUERIES):
    data = Path(path).read_bytes()
    require(
        hashlib.sha256(data).hexdigest() == QUERIES_SHA256,
        "queries-v2.json SHA-256 mismatch",
    )
    return parse_json_bytes(data, "queries", path)


def normalized(name):
    """Compare names without case, accents, spaces or punctuation."""
    text = unicodedata.normalize("NFKD", name).casefold()
    return "".join(c for c in text if c.isalnum()) or text.strip()


def artist_names(name):
    """Return the full credit and each separate name in it.

    Extra splits can only reject more tracks. Aliases and remix sources that do
    not appear in the credit still need the manual identity review.
    """
    text = unicodedata.normalize("NFKC", name)
    text = re.sub(r"[()\[\]{},;/&+|×、]", " , ", text)
    parts = re.split(
        r",|(?<!\S)(?:feat|ft)\."
        r"|(?<!\S)(?:featuring|feat|ft|with|and|vs\.?|x)(?!\S)",
        text,
        flags=re.IGNORECASE,
    )
    return {normalized(part) for part in [name, *parts] if part.strip()}


def isrcs(*values):
    codes = {re.sub(r"[\s-]", "", value).upper() for value in values if value}
    return {c for c in codes if re.fullmatch(r"[A-Z]{2}[A-Z0-9]{3}[0-9]{7}", c)}


def provider_key(track):
    return tuple(track[k].strip().casefold() for k in ("provider", "provider_track_id"))


def title_key(track):
    return normalized(track["title"]), normalized(track["artist"])


def track_artists(track):
    return set().union(*map(artist_names, [track["artist"], *track["contributors"]]))


def development_identities():
    """Identities of calibration and NSUAI-54 tracks, used only to reject overlap."""
    data = (INPUT / "manifest.json").read_bytes()
    require(
        hashlib.sha256(data).hexdigest() == CALIBRATION_MANIFEST_SHA256,
        "Calibration manifest SHA-256 mismatch",
    )
    samples = parse_json_bytes(data, "calibration manifest")["samples"]
    tracks = [*samples, *EXTRA_DEVELOPMENT_TRACKS]
    return {
        "file SHA-256": {
            sample[key] for sample in samples for key in ("source_sha256", "prepared_sha256")
        },
        "provider ID": {provider_key(sample) for sample in samples},
        "ISRC": isrcs(
            *(sample["provider_track_id"] for sample in samples),
            *(track["isrc"] for track in EXTRA_DEVELOPMENT_TRACKS),
        ),
        "title and artist": {title_key(track) for track in tracks},
        "artist": set().union(*(artist_names(track["artist"]) for track in tracks)),
    }


def overlap_kinds(track, reference):
    identities = {
        "file SHA-256": {track["source_sha256"], track["prepared_sha256"]},
        "provider ID": {provider_key(track)},
        "ISRC": isrcs(track["isrc"], track["provider_track_id"]),
        "title and artist": {title_key(track)},
        "artist": track_artists(track),
    }
    return {kind for kind, values in identities.items() if values & reference[kind]}


def is_date(value):
    try:
        return date.fromisoformat(value).isoformat() == value
    except (TypeError, ValueError):
        return False


def validate_track(track, index):
    label = f"track {index}"
    require(isinstance(track, dict), f"{label} must be an object")
    require(
        set(track) == TRACK_FIELDS,
        f"{label} has missing or unknown fields: {sorted(set(track) ^ TRACK_FIELDS)}",
    )
    for key in ("source_sha256", "prepared_sha256"):
        require(is_hex(track[key]), f"{label}: {key} must be a SHA-256")
    for key in TRACK_FIELDS - {
        "source_sha256",
        "prepared_sha256",
        "isrc",
        "contributors",
        "identity_review",
    }:
        require(is_text(track[key]), f"{label}: {key} must be non-blank text")
    require(
        track["isrc"] is None or (is_text(track["isrc"]) and isrcs(track["isrc"])),
        f"{label}: isrc must be null or a valid ISRC",
    )
    require(
        isinstance(track["contributors"], list) and all(map(is_text, track["contributors"])),
        f"{label}: contributors must be a list of names",
    )
    review = track["identity_review"]
    require(
        isinstance(review, dict)
        and review.get("result") == "no_overlap_found"
        and is_date(review.get("reviewed_on"))
        and sorted(review.get("checked", [])) == sorted(REVIEW_ITEMS)
        and is_text(review.get("notes")),
        f"{label}: identity_review is missing or incomplete",
    )


def validate_tracks(tracks):
    require(
        isinstance(tracks, list) and len(tracks) == SHAPE[1],
        f"Expected exactly {SHAPE[1]} tracks",
    )
    for index, track in enumerate(tracks):
        validate_track(track, index)
    for key in ("track_id", "source_sha256", "prepared_sha256"):
        values = {track[key] for track in tracks}
        require(len(values) == len(tracks), f"Duplicate {key}")
    require(
        len({provider_key(track) for track in tracks}) == len(tracks),
        "Duplicate provider and provider_track_id",
    )
    # isrcs() returns a set, so one track may have its own code in both fields.
    codes = [
        code
        for track in tracks
        for code in isrcs(track["isrc"], track["provider_track_id"])
    ]
    require(len(set(codes)) == len(codes), "Duplicate ISRC")
    require(
        Counter(track["genre"] for track in tracks)
        == dict.fromkeys(GENRES, TRACKS_PER_GENRE),
        f"Expected {TRACKS_PER_GENRE} tracks per genre",
    )
    reference = development_identities()
    for track in tracks:
        kinds = overlap_kinds(track, reference)
        require(
            not kinds,
            f"Development data overlap: {track['track_id']}: {', '.join(sorted(kinds))}",
        )
    seen = set()
    for track in tracks:
        names = track_artists(track)
        require(not names & seen, f"Repeated artist: {track['track_id']}")
        seen |= names


def load_vectors(data, name, shape, identities):
    """Read one NPZ file and check its vectors and its row identities."""
    with np.load(io.BytesIO(data), allow_pickle=False) as archive:
        require(
            set(archive.files) == {"embeddings", *identities},
            f"{name}: unexpected or missing arrays",
        )
        vectors = archive["embeddings"]
        for key, expected in identities.items():
            require(
                archive[key].tolist() == expected, f"{name}: {key} values or order differ"
            )
    require(vectors.shape == shape, f"{name}: expected shape {shape}")
    require(vectors.dtype == np.float32, f"{name}: expected float32")
    require(np.isfinite(vectors).all(), f"{name}: values must be finite")
    norms = np.linalg.norm(vectors.astype(np.float64), axis=1)
    require((norms > 0).all(), f"{name}: zero vector norm")
    # Adding 0.0 turns -0.0 into 0.0, so equal rows also have equal bytes.
    require(
        len({row.tobytes() for row in vectors + np.float32(0)}) == len(vectors),
        f"{name}: identical embedding rows",
    )
    return vectors, norms


def declared_kind(bundle):
    data = (Path(bundle) / "manifest.json").read_bytes()
    return parse_json_bytes(data, "manifest")["data_kind"]


def load_bundle(bundle):
    """Validate the stage-2 bundle. See the README and PREREGISTRATION_V2.md."""
    # Read each file once, so the checked bytes are the bytes that are used.
    files = {
        name: (Path(bundle) / name).read_bytes()
        for name in [*PINNED_FILES, "evidence.json"]
    }
    hashes = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    evidence = parse_json_bytes(files["evidence.json"], "evidence")
    require(
        isinstance(evidence["sha256"], dict)
        and set(evidence["sha256"]) == set(PINNED_FILES),
        "evidence.json must have SHA-256 pins for every input file",
    )
    for name in PINNED_FILES:
        require(hashes[name] == evidence["sha256"][name], f"{name} SHA-256 mismatch")
    manifest = parse_json_bytes(files["manifest.json"], "manifest")
    for name, content in [("manifest", manifest), ("evidence", evidence)]:
        require(content["schema_version"] == 1, f"{name}: schema_version must be 1")
    kind = manifest["data_kind"]
    require(
        kind in DATA_KINDS and evidence["data_kind"] == kind,
        "data_kind must be valid and identical in manifest and evidence",
    )
    require(manifest["segment_rule"] == SEGMENT_RULE, "Wrong segment_rule")
    require(
        is_hex(evidence["repository_commit"], 40),
        "repository_commit must be a full commit SHA",
    )
    require(evidence["queries_sha256"] == QUERIES_SHA256, "Wrong queries_sha256")
    for key, expected in [
        ("audio_profile", AUDIO_PROFILE),
        ("text_profile", TEXT_PROFILE),
    ]:
        require(evidence[key] == expected, f"{key} does not match the fixed profile")

    tracks = manifest["tracks"]
    validate_tracks(tracks)
    queries = load_queries()["queries"]
    audio, audio_norms = load_vectors(
        files["audio-embeddings.npz"],
        "audio",
        (SHAPE[1], TEXT_EMBEDDING_DIMENSION),
        {
            key: [track[field] for track in tracks]
            for key, field in [
                ("track_ids", "track_id"),
                ("prepared_sha256", "prepared_sha256"),
            ]
        },
    )
    # Same limit as the calibration evidence: audio vectors are stored normalized.
    require(np.allclose(audio_norms, 1, atol=1e-6, rtol=0), "audio: norm must be 1")
    text, _ = load_vectors(
        files["text-embeddings.npz"],
        "text",
        (SHAPE[0], TEXT_EMBEDDING_DIMENSION),
        {
            "query_ids": [query["query_id"] for query in queries],
            "text_sha256": [query["text_sha256"] for query in queries],
        },
    )
    return {
        "kind": kind,
        "tracks": tracks,
        "audio": audio,
        "text": text,
        "hashes": hashes,
        "repository_commit": evidence["repository_commit"],
    }


def band_counts(scores):
    """Count unrounded scores. Every edge is inclusive."""
    scores = np.asarray(scores)
    return {
        "in_band_count": int(((scores >= 10) & (scores <= 90)).sum()),
        "near_tail_count": int(((scores <= 1) | (scores >= 99)).sum()),
    }


def describe(values):
    percents = [0, 5, 25, 50, 75, 95, 100]
    quantiles = np.quantile(values, np.array(percents) / 100).tolist()
    return {
        "count": int(values.size),
        "mean": float(values.mean()),
        "population_std": float(values.std()),
        "quantiles_percent": dict(zip(map(str, percents), quantiles)),
    }


def share_summary(scores):
    counts = {
        **band_counts(scores),
        "zero_count": int((scores == 0).sum()),
        "hundred_count": int((scores == 100).sum()),
    }
    shares = {
        key.replace("count", "share"): value / scores.size for key, value in counts.items()
    }
    return {**counts, **shares}


def analyze(raw, configs):
    """Existing comparison metrics plus totals and per-query distributions."""
    scores, metrics = compare(raw, configs)
    for name, values in scores.items():
        metrics[name].update(share_summary(values), comparisons=int(values.size))
        metrics[name]["query_distributions"] = [
            {**describe(row), **share_summary(row)} for row in values
        ]
        for detail in metrics[name]["precision"].values():
            tied = sum(detail["query_tied_pairs"])
            total = detail["pairs_per_query"] * len(raw)
            detail.update(tied_pairs=tied, total_pairs=total, tie_rate=tied / total)
    return scores, metrics


def candidate_independent(audio, text, configs, raw, scores):
    """Recompute from embeddings after removing and reordering tracks."""
    count = len(audio)
    for picks in [
        np.arange(count)[::-1],
        np.arange(1, count),
        np.arange(0, count, 2),
        np.array([count // 2]),
    ]:
        part = reference_cosines(audio[picks], text)[0]
        if not np.array_equal(part, raw[:, picks]):
            return False
        for name, config in configs.items():
            if not np.array_equal(transform(part, config), scores[name][:, picks]):
                return False
    return True


def accuracy_errors(raw, scores, metrics, configs, independent):
    errors = []
    if configs != load_parameters():
        errors.append("The frozen parameters changed")
    if not independent:
        errors.append("The candidate independence check failed")
    for name, values in scores.items():
        # Checked first because NaN would make the other comparisons look clean.
        if (
            values.shape != raw.shape
            or not np.isfinite(values).all()
            or values.min() < 0
            or values.max() > 100
        ):
            errors.append(f"{name}: scores must be finite and within 0-100")
        if metrics[name]["domain_check"]["monotonic_violations"]:
            errors.append(f"{name}: monotonicity violations")
        if metrics[name]["ranking_inversions"]:
            errors.append(f"{name}: ranking inversions")
        if not metrics[name]["subset_invariant"]:
            errors.append(f"{name}: candidate independence check failed")
    return errors


def distribution_gate(in_band_count, near_tail_count, sigmoid_ties, baseline_ties):
    return {
        "in_band": in_band_count >= MIN_IN_BAND,
        "near_tail": near_tail_count <= MAX_NEAR_TAIL,
        "one_decimal_ties": sigmoid_ties <= baseline_ties,
    }


def decide(kind, errors, gate):
    if kind == "synthetic":
        return "SYNTHETIC_ONLY"
    if errors or kind != "independent_real":
        return "INVALID"
    return "DISTRIBUTION_PASS" if all(gate.values()) else "HOLD"


def assess(raw, configs, kind, independent):
    """Apply the pre-registered criteria. Only all 297 comparisons reach the gate."""
    raw = checked(raw)
    require(raw.shape == SHAPE, f"Expected {SHAPE} cosines")
    scores, metrics = analyze(raw, configs)
    errors = accuracy_errors(raw, scores, metrics, configs, independent)
    result = {"verdict": decide(kind, errors, {}), "accuracy": {"errors": errors}}
    if errors:
        return scores, result

    sigmoid = metrics["sigmoid"]
    observed = {
        **{key: sigmoid[key] for key in ("in_band_count", "near_tail_count")},
        "sigmoid_ties": sigmoid["precision"]["one_decimal"]["tied_pairs"],
        "baseline_ties": metrics["baseline"]["precision"]["one_decimal"]["tied_pairs"],
    }
    gate = distribution_gate(**observed)
    queries = load_queries()["queries"]
    # Every per-query list in a report follows the order of its query_ids.
    reports = {
        "all": {
            "query_ids": [query["query_id"] for query in queries],
            "raw_cosine": describe(raw),
            "metrics": metrics,
        }
    }
    for group in GROUPS:
        rows = [q for q, query in enumerate(queries) if query["group"] == group]
        part = raw[rows]
        reports[group] = {
            "query_ids": [queries[q]["query_id"] for q in rows],
            "raw_cosine": describe(part),
            "metrics": analyze(part, configs)[1],
        }
    result.update(
        verdict=decide(kind, errors, gate),
        distribution_gate={
            "criteria": {
                "comparisons": raw.size,
                "min_in_band_count": MIN_IN_BAND,
                "max_near_tail_count": MAX_NEAR_TAIL,
                "one_decimal_ties": "sigmoid_ties <= baseline_ties",
            },
            "observed": observed,
            "checks": gate,
        },
        reports=reports,
    )
    return scores, result


def difference(new, old):
    return {
        "mean": new["mean"] - old["mean"],
        "population_std": new["population_std"] - old["population_std"],
        "quantiles_percent": {
            key: value - old["quantiles_percent"][key]
            for key, value in new["quantiles_percent"].items()
        },
    }


def calibration_reference(raw, scores, calibration_raw, configs):
    """Describe the shift from calibration. This never reaches the criteria."""
    new = {"raw_cosine": describe(raw)}
    old = {"raw_cosine": describe(calibration_raw)}
    for name, config in configs.items():
        new[name] = describe(scores[name])
        old[name] = describe(transform(calibration_raw, config))
    return {
        "role": "reference only; not part of the counts, criteria or verdict",
        "raw_cosine": old.pop("raw_cosine"),
        "scores": old,
        "validation_minus_calibration": {
            "raw_cosine": difference(new["raw_cosine"], describe(calibration_raw)),
            "scores": {name: difference(new[name], old[name]) for name in configs},
        },
    }


def prepare_output(output, bundle):
    """Resolve links and '..' first, then refuse unsafe or used directories."""
    output, bundle = Path(output).resolve(), Path(bundle).resolve()
    blocked = [bundle, *(folder.resolve() for folder in EVIDENCE_DIRS)]
    require(
        not any(output == folder or folder in output.parents for folder in blocked)
        and output not in bundle.parents,
        f"Unsafe output directory: {output.name}",
    )
    require(
        not output.exists() or (output.is_dir() and not any(output.iterdir())),
        f"Output must be a new or empty directory: {output.name}",
    )
    output.mkdir(parents=True, exist_ok=True)
    return output


def write_scores(path, tracks, raw, scores):
    queries = load_queries()["queries"]
    with path.open("x", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            ["query_id", "group", "track_id", "raw_cosine", "raw_rank", *scores]
        )
        for q, (query, row) in enumerate(zip(queries, raw)):
            for rank, t in enumerate(np.argsort(-row, kind="stable"), 1):
                values = [float(score[q, t]) for score in scores.values()]
                identity = [query["query_id"], query["group"], tracks[t]["track_id"]]
                writer.writerow([*identity, float(row[t]), rank, *values])


def plot_results(output, kind, raw, scores, metrics, calibration_raw, configs):
    """Write six plots. Raises ImportError when matplotlib is not installed."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    if kind == "synthetic":
        label = "SYNTHETIC DATA - CODE TEST ONLY, NOT A VALIDATION RESULT"
    else:
        label = "INDEPENDENT REAL DATA - distribution check only"
    query_count, track_count = raw.shape
    footer = (
        f"{query_count} queries x {track_count} tracks = {raw.size} repeated, "
        "non-independent comparisons. "
        "Frozen parameters. Display scores are not probabilities.\n"
        "Not v1 adoption. Semantic quality and recommendation accuracy not evaluated."
    )
    names = list(configs)
    palette = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac"]
    colors = dict(zip(names, palette))
    x = np.arange(len(names))
    style = {
        "font.size": 9,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.edgecolor": "#c2c2c2",
        "axes.axisbelow": True,
        "grid.color": "#e7e7e7",
        "text.color": "#191919",
        "axes.labelcolor": "#666666",
        "xtick.color": "#666666",
        "ytick.color": "#666666",
    }
    saved = []

    def save(fig, filename, title):
        fig.suptitle(f"{label}\n{title}", fontsize=11)
        fig.text(0.5, 0.01, footer, ha="center", va="bottom", fontsize=7)
        fig.tight_layout(rect=(0, 0.07, 1, 0.98))
        fig.savefig(output / filename, dpi=110, metadata={"Description": label})
        plt.close(fig)
        saved.append(filename)

    def grouped_bars(ax, series, text):
        width = 0.8 / len(series)
        for i, (series_name, values) in enumerate(series.items()):
            offset = (i - (len(series) - 1) / 2) * width
            bars = ax.bar(
                x + offset, values, width * 0.9, color=palette[i], label=series_name
            )
            ax.bar_label(bars, fmt=text, fontsize=7, padding=2)
        ax.set_xticks(x, names)
        # Rates cannot be negative. Keep room for labels, even when all are zero.
        highest = max(max(values) for values in series.values())
        ax.set_ylim(0, 1.15 * highest or 1)
        ax.grid(axis="y")
        ax.legend(frameon=False, ncols=len(series), loc="lower left", bbox_to_anchor=(0, 1))

    with plt.rc_context(style):
        fig, ax = plt.subplots(figsize=(10, 5.5))
        bins = np.linspace(
            min(raw.min(), calibration_raw.min()), max(raw.max(), calibration_raw.max()), 31
        )
        for values, name, color in [
            (calibration_raw, "calibration reference (n=800)", palette[0]),
            (raw, f"{kind} (n={raw.size})", palette[1]),
        ]:
            weights = np.full(values.size, 100 / values.size)
            ax.hist(
                values.ravel(), bins, weights=weights, histtype="step", lw=2, color=color, label=name
            )
        ax.set(xlabel="Raw cosine", ylabel="Share of each dataset (%)")
        ax.grid(axis="y")
        ax.legend(frameon=False)
        save(fig, "01_raw_cosine.png", "Raw cosine distributions")

        fig, ax = plt.subplots(figsize=(10, 6))
        low = min(raw.min(), calibration_raw.min()) - 0.05
        high = max(raw.max(), calibration_raw.max()) + 0.05
        grid = np.linspace(max(-1, low), min(1, high), 1000)
        for name, line in zip(names, ["-", "--", "-.", ":", "-"]):
            values = transform(grid, configs[name])
            ax.plot(grid, values, line, lw=2, color=colors[name], label=name)
        ax.plot(
            raw.ravel(), np.full(raw.size, -5), "|", color="#191919", alpha=0.4, label="observed"
        )
        ax.set(xlabel="Raw cosine", ylabel="Display score", ylim=(-8, 102))
        ax.grid()
        ax.legend(frameon=False)
        save(fig, "02_transform_curves.png", "Frozen curves and observed raw cosines")

        fig, axes = plt.subplots(1, len(names), figsize=(15, 4.5), sharey=True)
        for ax, name in zip(axes, names):
            ax.hist(
                scores[name].ravel(), np.arange(0, 101, 10), color=colors[name], rwidth=0.9
            )
            ax.set(title=name, xlabel="Display score", xlim=(0, 100))
            ax.grid(axis="y")
        axes[0].set_ylabel("Comparisons")
        save(fig, "03_score_distributions.png", "Score distribution by transform")

        fig, axes = plt.subplots(len(names), 1, figsize=(11, 13), sharex=True)
        for ax, name in zip(axes, names):
            ax.boxplot(scores[name].T, medianprops={"color": colors[name], "lw": 2})
            ax.set(title=name, ylabel="Display score", ylim=(-3, 103))
            ax.grid(axis="y")
        axes[-1].set_xticks(
            range(1, SHAPE[0] + 1), [q["query_id"] for q in load_queries()["queries"]]
        )
        title = f"Score distribution by query ({track_count} tracks each)"
        save(fig, "04_query_boxplots.png", title)

        fig, ax = plt.subplots(figsize=(12, 5.5))
        tails = {
            "score <= 1": "le_one_count",
            "score >= 99": "ge_99_count",
            "exactly 0": "zero_count",
            "exactly 100": "hundred_count",
        }
        series = {
            title: [100 * metrics[n][key] / raw.size for n in names]
            for title, key in tails.items()
        }
        grouped_bars(ax, series, "%.1f")
        ax.set_ylabel(f"Share of {raw.size} comparisons (%)")
        save(fig, "05_tail_shares.png", "Near-tail and exact 0/100 shares")

        fig, ax = plt.subplots(figsize=(12, 5.5))
        precisions = {
            "before rounding": "exact",
            "one decimal (criterion)": "one_decimal",
            "integer (UI reference only)": "integer",
        }
        series = {
            title: [100 * metrics[n]["precision"][key]["tie_rate"] for n in names]
            for title, key in precisions.items()
        }
        grouped_bars(ax, series, "%.2f")
        pairs = metrics[names[0]]["precision"]["one_decimal"]["total_pairs"]
        ax.set_ylabel(f"Tied pairs (% of {pairs} within-query pairs)")
        save(fig, "06_tie_rates.png", "Tie rates by rounding")
    return saved


def run(bundle, output):
    """Validate the bundle and write every result except the report itself."""
    report = {
        "schema_version": 1,
        "experiment": "NSUAI-39 Sigmoid independent distribution validation",
        "pre_registration_version": 2,
        "data_kind": None,
        "is_real_validation": False,
        "v1_adopted": False,
        "semantic_quality": "not_evaluated",
        "notes": [
            "Distribution check only. It does not show better recommendation accuracy.",
            "Queries and tracks repeat, so the comparisons are not independent samples.",
            "Display scores are not probabilities. Ranking uses raw cosine only.",
            "Exact 0/100 saturation and monotonicity only detect implementation errors.",
            "Rounding is for analysis only. Integer ties are not a criterion.",
        ],
        "provenance": {
            "script_sha256": sha(__file__),
            "comparison_script_sha256": sha(sys.modules[compare.__module__].__file__),
            "python": platform.python_version(),
            "numpy": np.__version__,
        },
    }
    try:
        report["data_kind"] = declared_kind(bundle)
        data = load_bundle(bundle)
        configs = load_parameters()
        raw = checked(reference_cosines(data["audio"], data["text"])[0])
        scores = {name: transform(raw, config) for name, config in configs.items()}
        independent = candidate_independent(
            data["audio"], data["text"], configs, raw, scores
        )
        scores, result = assess(raw, configs, data["kind"], independent)
        calibration_raw = load_evidence()[0]
    except INPUT_ERRORS as error:
        detail = error
        if isinstance(error, OSError) and error.filename:
            # Keep private machine paths out of the report.
            detail = f"{error.strerror}: {Path(error.filename).name}"
        message = f"{type(error).__name__}: {detail}"
        report["verdict"] = decide(report["data_kind"], [message], {})
        report["accuracy"] = {"errors": [message]}
        return report

    report.update(result, parameters=configs)
    report["input_sha256"] = {
        **data["hashes"],
        "queries-v2.json": QUERIES_SHA256,
        "comparison.json": COMPARISON_SHA256,
    }
    report["provenance"]["declared_repository_commit"] = data["repository_commit"]
    if result["accuracy"]["errors"]:
        return report
    report["is_real_validation"] = data["kind"] == "independent_real"
    report["calibration_reference"] = calibration_reference(
        raw, scores, calibration_raw, configs
    )
    write_scores(output / "scores.csv", data["tracks"], raw, scores)
    metrics = result["reports"]["all"]["metrics"]
    try:
        report["plots"] = plot_results(
            output, data["kind"], raw, scores, metrics, calibration_raw, configs
        )
    except ImportError:
        report["plots"] = "not_generated_matplotlib_unavailable"
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        output = prepare_output(args.output, args.bundle)
    except (ValueError, OSError) as error:
        print(error, file=sys.stderr)
        return 2
    report = run(args.bundle, output)
    with (output / "report.json").open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(report, indent=2, allow_nan=False) + "\n")
    errors = report["accuracy"]["errors"]
    summary = {
        "verdict": report["verdict"],
        "v1_adopted": False,
        "semantic_quality": "not_evaluated",
        "errors": errors,
        "plots": report.get("plots"),
    }
    print(json.dumps(summary))
    return 1 if errors or report["verdict"] == "INVALID" else 0


if __name__ == "__main__":
    sys.exit(main())
