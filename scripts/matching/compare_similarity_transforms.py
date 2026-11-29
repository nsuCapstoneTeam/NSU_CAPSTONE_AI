"""Offline, frozen display-transform comparison. Never changes production ranking."""

import argparse
import csv
import hashlib
import json
import math
import platform
import subprocess
from pathlib import Path

import numpy as np

from app.matching.normalization import normalize_semantic_score
from scripts.embedding.generate_calibration_audio_embeddings import (
    artifact_content_digest,
)

ROOT = Path(__file__).resolve().parents[2]
INPUT = ROOT / "docs/experiments/audio-similarity-calibration"
OUTPUT = ROOT / "docs/experiments/similarity-transform-comparison"
RAW_EVIDENCE_SHA256 = "457154066e63df37c3f4afa874d1a72506f0944ada6d187ea0dc712c8f7e38da"


def reference_cosines(audio, text):
    """Binary64 fsum reference, independent of float32 BLAS reduction order.

    gamma_(3d+16) * sum(abs(products)) conservatively bounds conventional
    binary64 norm/normalization/dot roundoff (unit roundoff eps/2). fsum
    improves accumulation; the bound remains conservative for these finite,
    nonzero-normal calibration vectors. It is not a float32 acceptance gate.
    """
    normalized = []
    for row in text:
        values = [float(value) for value in row]
        norm = math.sqrt(math.fsum(value * value for value in values))
        normalized.append([value / norm for value in values])
    vectors = [[float(value) for value in row] for row in audio]
    reference = []
    absolute_products = []
    for row in normalized:
        reference.append(
            [math.fsum(x * y for x, y in zip(row, vector)) for vector in vectors]
        )
        absolute_products.extend(
            math.fsum(abs(x * y) for x, y in zip(row, vector)) for vector in vectors
        )
    operation_bound = 3 * text.shape[1] + 16
    unit_roundoff = np.finfo(np.float64).eps / 2
    gamma = operation_bound * unit_roundoff / (1 - operation_bound * unit_roundoff)
    return np.asarray(reference), float(gamma * max(absolute_products))


def validate_cosines(raw, audio, text):
    reference, roundoff_bound = reference_cosines(audio, text)
    if raw.shape != (16, 50) or not np.allclose(reference, raw, atol=1e-7, rtol=0):
        raise ValueError("Raw cosine reproduction mismatch")
    # Historical float32 reduction order is diagnostic only: CPU/BLAS kernels
    # can differ by multiple float32 ulps for the identical source vectors.
    current_float32 = text / np.linalg.norm(text, axis=1, keepdims=True) @ audio.T
    return {
        "method": "binary64 math.fsum normalization and dot; independent of BLAS",
        "unchanged_acceptance_atol": 1e-7,
        "acceptance_rtol": 0,
        "max_float64_reference_delta": float(np.max(np.abs(reference - raw))),
        "conservative_float64_roundoff_bound": roundoff_bound,
        "max_current_float32_blas_delta_diagnostic_only": float(
            np.max(np.abs(current_float32 - raw))
        ),
    }


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def checked(values):
    values = np.asarray(values, dtype=np.float64)
    if values.size == 0 or not np.isfinite(values).all() or (np.abs(values) > 1).any():
        raise ValueError("Expected nonempty finite cosine values in [-1, 1]")
    return values


def fit_candidates(raw):
    """Fit ONCE to the global calibration population, never a request cohort."""
    raw = checked(raw)
    knots = np.quantile(raw, [0.05, 0.25, 0.5, 0.75, 0.95])
    q10, q90 = np.quantile(raw, [0.1, 0.9])
    if (np.diff(knots) <= 0).any() or q90 <= q10:
        raise ValueError("Degenerate calibration quantiles")
    return {
        "baseline": {"kind": "baseline"},
        "theoretical_linear": {"kind": "linear", "lower": -1.0, "upper": 1.0},
        "quantile_linear": {
            "kind": "linear",
            "lower": float(knots[0]),
            "upper": float(knots[-1]),
        },
        "piecewise": {
            "kind": "piecewise",
            "knots": knots.tolist(),
            "anchors": [0.0, 25.0, 50.0, 75.0, 100.0],
        },
        "sigmoid": {
            "kind": "sigmoid",
            "midpoint": float((q10 + q90) / 2),
            "slope": float(2 * math.log(9) / (q90 - q10)),
        },
    }


def transform(raw, config):
    raw = checked(raw)
    kind = config["kind"]
    if kind == "baseline":
        return np.array([normalize_semantic_score(float(x)) for x in raw.flat]).reshape(
            raw.shape
        )
    if kind == "linear":
        low, high = config["lower"], config["upper"]
        if not np.isfinite([low, high]).all() or not -1 <= low < high <= 1:
            raise ValueError("Invalid linear bounds")
        return np.clip(100 * (raw - low) / (high - low), 0, 100)
    if kind == "piecewise":
        knots, anchors = np.asarray(config["knots"]), np.asarray(config["anchors"])
        if (
            knots.ndim != 1
            or anchors.shape != knots.shape
            or len(knots) < 2
            or not np.isfinite(knots).all()
            or not np.isfinite(anchors).all()
            or (np.diff(knots) <= 0).any()
            or (np.diff(anchors) <= 0).any()
            or knots[0] < -1
            or knots[-1] > 1
            or anchors[0] != 0
            or anchors[-1] != 100
        ):
            raise ValueError("Invalid piecewise knots/anchors")
        return np.interp(raw, knots, anchors)
    if kind == "sigmoid":
        midpoint, slope = config["midpoint"], config["slope"]
        if (
            not np.isfinite([midpoint, slope]).all()
            or not -1 <= midpoint <= 1
            or slope <= 0
        ):
            raise ValueError("Invalid sigmoid parameters")
        z = slope * (raw - midpoint)
        # exp(-abs(z)) is stable even for extreme valid positive slopes.
        tail = np.exp(-np.abs(z))
        return 100 * np.where(z >= 0, 1 / (1 + tail), tail / (1 + tail))
    raise ValueError("Unknown transform")


def load_evidence(folder=INPUT):
    folder = Path(folder)
    raw_path = folder / "artifacts/calibration-v1-raw-cosine.json"
    evidence = read_json(raw_path)
    hashes = {
        str(p.relative_to(folder)): sha(p)
        for p in [raw_path, folder / "manifest.json", folder / "event-queries.json"]
    }
    arrays = {}
    for kind, ids_key, size in [("audio", "sample_ids", 50), ("text", "query_ids", 16)]:
        path = folder / f"artifacts/calibration-v1-{kind}-embeddings.npz"
        meta = read_json(folder / f"{kind}-embedding-evidence.json")
        artifact_meta = (
            meta["artifact"]
            if kind == "audio"
            else meta["embedding_output"]["artifact"]
        )
        if (
            sha(path) != evidence["inputs"][kind]["artifact_sha256"]
            or sha(path) != artifact_meta["sha256"]
        ):
            raise ValueError(f"{kind} artifact SHA mismatch")
        with np.load(path, allow_pickle=False) as archive:
            vectors, ids = archive["embeddings"], archive[ids_key].tolist()
        if (
            vectors.shape != (size, 1024)
            or vectors.dtype != np.float32
            or not np.isfinite(vectors).all()
        ):
            raise ValueError(f"Invalid {kind} vectors")
        norms = np.linalg.norm(vectors, axis=1)
        if (norms == 0).any() or (
            kind == "audio" and not np.allclose(norms, 1, atol=1e-6, rtol=0)
        ):
            raise ValueError(f"Invalid {kind} vector norms")
        if len(set(ids)) != size or ids != evidence[ids_key]:
            raise ValueError(f"Invalid {kind} identity/order")
        if (
            kind == "audio"
            and artifact_content_digest(vectors, ids)
            != meta["artifact"]["content_digest"]
        ):
            raise ValueError("Audio decoded content digest mismatch")
        arrays[kind] = vectors
        hashes[str(path.relative_to(folder))] = sha(path)
        hashes[f"{kind}-embedding-evidence.json"] = sha(
            folder / f"{kind}-embedding-evidence.json"
        )
    manifest = read_json(folder / "manifest.json")
    queries = read_json(folder / "event-queries.json")
    if hashes["manifest.json"] != evidence["inputs"]["audio"]["manifest_sha256"]:
        raise ValueError("Manifest SHA mismatch")
    text_meta = read_json(folder / "text-embedding-evidence.json")
    if (
        hashes["event-queries.json"]
        != text_meta["input_identity"]["event_queries_bytes_sha256"]
    ):
        raise ValueError("Query SHA mismatch")
    if [x["sample_id"] for x in manifest["samples"]] != evidence["sample_ids"]:
        raise ValueError("Manifest order mismatch")
    if [
        x["query_id"]
        for x in queries["queries"]
        if x["selection_status"] == "active_v1"
    ] != evidence["query_ids"]:
        raise ValueError("Active query order mismatch")
    text = arrays["text"]
    raw = checked(evidence["cosine_matrix"])
    numerical_validation = validate_cosines(raw, arrays["audio"], text)
    if len(evidence["rankings"]) != len(evidence["query_ids"]):
        raise ValueError("Stored raw ranking count mismatch")
    for row, ranking, query_id in zip(raw, evidence["rankings"], evidence["query_ids"]):
        expected = [
            (evidence["sample_ids"][i], float(row[i]))
            for i in np.argsort(-row, kind="stable")
        ]
        actual = [(x["sample_id"], x["raw_cosine"]) for x in ranking["descending"]]
        if ranking["query_id"] != query_id or actual != expected:
            raise ValueError("Stored raw ranking mismatch")
    baseline = transform(raw, {"kind": "baseline"})
    if int((baseline == 100).sum()) != 59:
        raise ValueError("Historical baseline no longer reproduces")
    # Pin bytes in addition to numerical validation: even a coordinated edit to
    # matrix and rankings inside the arithmetic tolerance is not original data.
    if sha(raw_path) != RAW_EVIDENCE_SHA256:
        raise ValueError("Original raw evidence SHA mismatch")
    return (
        raw,
        evidence["query_ids"],
        evidence["sample_ids"],
        hashes,
        numerical_validation,
    )


def ties(row):
    _, counts = np.unique(row, return_counts=True)
    return int(np.sum(counts * (counts - 1) // 2))


def summarize(raw, scores):
    order = np.argsort(-raw, axis=1, kind="stable")
    ranked = np.take_along_axis(scores, order, axis=1)
    denominator = raw.shape[1] * (raw.shape[1] - 1) // 2
    result = {
        "mean": float(scores.mean()),
        "population_std": float(scores.std()),
        "quantiles_percent": dict(
            zip(
                map(str, [0, 5, 25, 50, 75, 95, 100]),
                np.quantile(scores, [0, 0.05, 0.25, 0.5, 0.75, 0.95, 1]).tolist(),
            )
        ),
        "zero_count": int((scores == 0).sum()),
        "hundred_count": int((scores == 100).sum()),
        "le_one_count": int((scores <= 1).sum()),
        "ge_99_count": int((scores >= 99).sum()),
        "histogram_counts_10point": np.histogram(scores, bins=np.arange(0, 101, 10))[
            0
        ].tolist(),
        "top1_minus_top2": (ranked[:, 0] - ranked[:, 1]).tolist(),
        "top1_minus_top5": (ranked[:, 0] - ranked[:, 4]).tolist(),
        "top5_in_raw_order": ranked[:, :5].tolist(),
        "ranking_inversions": int((np.diff(ranked, axis=1) > 0).sum()),
        "query_statistics": [
            {
                "mean": float(r.mean()),
                "std": float(r.std()),
                "min": float(r.min()),
                "max": float(r.max()),
            }
            for r in scores
        ],
        "precision": {},
    }
    for name, rounded in [
        ("exact", scores),
        ("one_decimal", np.round(scores, 1)),
        ("integer", np.round(scores, 0)),
    ]:
        tie_counts = [ties(row) for row in rounded]
        ranked_round = np.take_along_axis(rounded, order, axis=1)
        result["precision"][name] = {
            "unique_scores": int(np.unique(rounded).size),
            "query_tied_pairs": tie_counts,
            "query_tied_pair_ratios": [x / denominator for x in tie_counts],
            "pairs_per_query": denominator,
            "top1_top2_tied_queries": int(
                (ranked_round[:, 0] == ranked_round[:, 1]).sum()
            ),
        }
    return result


def compare(raw, configs):
    scores = {name: transform(raw, config) for name, config in configs.items()}
    metrics = {name: summarize(raw, value) for name, value in scores.items()}
    grid = np.linspace(-1, 1, 10001)
    for name, config in configs.items():
        domain = transform(grid, config)
        metrics[name]["domain_check"] = {
            "grid_points": len(grid),
            "min": float(domain.min()),
            "max": float(domain.max()),
            "monotonic_violations": int((np.diff(domain) < 0).sum()),
            "flat_steps": int((np.diff(domain) == 0).sum()),
        }
        metrics[name]["subset_invariant"] = bool(
            np.array_equal(transform(raw[:, ::-2], config), scores[name][:, ::-2])
        )
    return scores, metrics


def plot_results(raw, scores, metrics, configs, query_ids, output):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams.update({"font.size": 9, "figure.dpi": 110})
    names = list(scores)
    footer = "Calibration only: 16 queries x 50 tracks = 800; frozen global parameters; display score is not probability"
    definitions = (
        "baseline: clamp(250c); theoretical: 50(c+1); quantile: clamp(100(c-L)/(U-L))\n"
        f"L={configs['quantile_linear']['lower']:.9f}; U={configs['quantile_linear']['upper']:.9f}; "
        "piecewise knots="
        + ", ".join(f"{x:.6f}" for x in configs["piecewise"]["knots"])
        + " -> [0,25,50,75,100]\n"
        f"sigmoid: 100/(1+exp(-k(c-m))); m={configs['sigmoid']['midpoint']:.9f}; k={configs['sigmoid']['slope']:.9f}"
    )

    def save(fig, filename, title):
        fig.suptitle(title)
        fig.text(0.5, 0.015, footer + "\n" + definitions, ha="center", fontsize=6)
        fig.tight_layout(rect=(0, 0.15, 1, 0.95))
        fig.savefig(
            output / filename,
            metadata={"Description": json.dumps(configs, sort_keys=True)},
        )
        plt.close(fig)

    fig, ax = plt.subplots(figsize=(10, 5))
    ax.hist(raw.flat, bins=30)
    ax.set(xlabel="Raw cosine", ylabel="Pair count")
    save(fig, "01_raw_histogram.png", "Original raw cosine distribution")
    for filename, bounds, title in [
        (
            "02_candidate_curves.png",
            (-0.1, 0.7),
            "Candidate definitions (comparison window)",
        ),
        ("03_full_domain.png", (-1, 1), "Full valid cosine domain"),
        (
            "04_observed_domain.png",
            (float(raw.min()), float(raw.max())),
            "Observed calibration domain",
        ),
    ]:
        fig, ax = plt.subplots(figsize=(11, 6))
        grid = np.linspace(*bounds, 2000)
        for name, config in configs.items():
            ax.plot(grid, transform(grid, config), label=name)
        ax.set(xlabel="Raw cosine", ylabel="Display score", ylim=(-2, 102))
        ax.legend()
        ax.grid(alpha=0.2)
        save(fig, filename, title)
    fig, axes = plt.subplots(1, 5, figsize=(16, 4), sharey=True)
    for ax, name in zip(axes, names):
        ax.hist(scores[name].flat, bins=np.arange(0, 101, 10))
        ax.set(title=name, xlabel="Score", xlim=(0, 100))
    axes[0].set_ylabel("Pair count")
    save(fig, "05_score_histograms.png", "Score distributions: identical 800 raw pairs")
    fig, axes = plt.subplots(5, 1, figsize=(14, 15), sharex=True)
    for ax, name in zip(axes, names):
        ax.boxplot(scores[name].T, tick_labels=query_ids)
        ax.set(ylabel=name, ylim=(-2, 102))
    axes[-1].tick_params(axis="x", rotation=45)
    save(
        fig,
        "06_query_boxplots.png",
        "Query-specific score distributions (50 tracks each)",
    )
    fig, ax = plt.subplots(figsize=(11, 5))
    x = np.arange(5)
    ax.bar(
        x - 0.18, [metrics[n]["zero_count"] / 8 for n in names], 0.36, label="0 points"
    )
    ax.bar(
        x + 0.18,
        [metrics[n]["hundred_count"] / 8 for n in names],
        0.36,
        label="100 points",
    )
    ax.set(xticks=x, xticklabels=names, ylabel="Percent of 800 pairs")
    ax.legend()
    save(fig, "07_saturation.png", "Exact endpoint saturation")
    fig, ax = plt.subplots(figsize=(11, 5))
    for i, precision in enumerate(["exact", "one_decimal", "integer"]):
        ax.bar(
            x + (i - 1) * 0.25,
            [
                100
                * np.mean(metrics[n]["precision"][precision]["query_tied_pair_ratios"])
                for n in names
            ],
            0.25,
            label=precision,
        )
    ax.set(
        xticks=x,
        xticklabels=names,
        ylabel="Mean query tied-pair percent (denominator 1225)",
    )
    ax.legend()
    save(fig, "08_ties.png", "Exact float64 equality versus NumPy half-even rounding")
    fig, axes = plt.subplots(4, 4, figsize=(16, 13), sharex=True, sharey=True)
    for index, ax in enumerate(axes.flat):
        for name in names:
            ax.plot(
                range(1, 6),
                metrics[name]["top5_in_raw_order"][index],
                marker=".",
                label=name,
            )
        ax.set(title=query_ids[index], xticks=range(1, 6), ylim=(0, 102))
    axes[0, 0].legend(fontsize=6)
    save(fig, "09_top5.png", "Top 1-5 display scores; order remains raw cosine ranking")
    fig, axes = plt.subplots(1, 2, figsize=(13, 5))
    for ax, key in zip(axes, ["top1_minus_top2", "top1_minus_top5"]):
        ax.boxplot([metrics[n][key] for n in names], tick_labels=names)
        ax.set(title=key, ylabel="Score gap")
        ax.tick_params(axis="x", rotation=20)
    save(fig, "10_top_gaps.png", "Top score gap distribution over 16 queries")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=INPUT)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args(argv)
    if (
        args.output.resolve() == args.input.resolve()
        or args.input.resolve() in args.output.resolve().parents
    ):
        raise ValueError("Comparison output must not overwrite historical evidence")
    raw, queries, samples, hashes, numerical_validation = load_evidence(args.input)
    configs = fit_candidates(raw)
    scores, metrics = compare(raw, configs)
    args.output.mkdir(parents=True, exist_ok=True)
    import matplotlib

    result = {
        "schema_version": 1,
        "status": "offline_distribution_comparison_not_production_selection",
        "shape": list(raw.shape),
        "input_sha256": hashes,
        "numerical_validation": numerical_validation,
        "parameters": configs,
        "rounding": "NumPy round, nearest ties-to-even, binary float64; exact ties mean exact equality",
        "metrics": metrics,
        "raw_summary": {
            "min": float(raw.min()),
            "max": float(raw.max()),
            "mean": float(raw.mean()),
            "population_std": float(raw.std()),
        },
        "provenance": {
            "source_commit": subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
            ).strip(),
            "script_sha256": sha(__file__),
            "python": platform.python_version(),
            "numpy": np.__version__,
            "matplotlib": matplotlib.__version__,
            "command": "python -m scripts.matching.compare_similarity_transforms",
        },
    }
    (args.output / "comparison.json").write_text(
        json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    with (args.output / "scores.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["query_id", "sample_id", "raw_rank", "raw_cosine", *scores])
        for q, row in enumerate(raw):
            for rank, s in enumerate(np.argsort(-row, kind="stable"), 1):
                writer.writerow(
                    [
                        queries[q],
                        samples[s],
                        rank,
                        row[s],
                        *[values[q, s] for values in scores.values()],
                    ]
                )
    plot_results(raw, scores, metrics, configs, queries, args.output)
    print(
        json.dumps(
            {
                "output": str(args.output),
                "pairs": raw.size,
                "baseline_hundred": metrics["baseline"]["hundred_count"],
            }
        )
    )


if __name__ == "__main__":
    main()
