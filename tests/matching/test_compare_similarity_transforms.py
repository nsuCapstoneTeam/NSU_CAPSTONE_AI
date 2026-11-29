"""Offline mathematical checks; no inference, audio download or semantic labels."""

import csv
import json
import shutil

import numpy as np
import pytest

from scripts.matching.compare_similarity_transforms import (
    INPUT,
    OUTPUT,
    checked,
    compare,
    fit_candidates,
    load_evidence,
    summarize,
    ties,
    transform,
)


@pytest.fixture(scope="module")
def evidence():
    return load_evidence()


def test_original_npz_raw_ranking_and_baseline(evidence):
    raw, queries, samples, hashes, error = evidence
    assert raw.shape == (16, 50) and len(queries) == 16 and len(samples) == 50
    assert len(hashes) == 7 and error <= 1e-7
    scores = transform(raw, {"kind": "baseline"})
    assert (scores == 100).sum() == 59
    assert (scores == 100).mean() == 0.07375


@pytest.mark.parametrize(
    "field",
    [
        "manifest.json",
        "event-queries.json",
        "artifacts/calibration-v1-audio-embeddings.npz",
    ],
)
def test_tampered_input_rejected(tmp_path, field):
    shutil.copytree(INPUT, tmp_path / "evidence")
    path = tmp_path / "evidence" / field
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError, match="SHA"):
        load_evidence(tmp_path / "evidence")


@pytest.mark.parametrize("change", ["missing", "duplicate", "reordered", "value"])
def test_invalid_stored_ranking_rejected(tmp_path, change):
    shutil.copytree(INPUT, tmp_path / "evidence")
    path = tmp_path / "evidence/artifacts/calibration-v1-raw-cosine.json"
    data = json.loads(path.read_text())
    if change == "missing":
        data["rankings"].pop()
    elif change == "duplicate":
        data["rankings"][1] = data["rankings"][0]
    elif change == "reordered":
        data["rankings"].reverse()
    else:
        data["rankings"][0]["descending"][0]["raw_cosine"] += 0.01
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="ranking"):
        load_evidence(tmp_path / "evidence")


def test_frozen_parameters_round_trip_and_subset_invariance(evidence):
    raw = evidence[0]
    configs = fit_candidates(raw)
    assert configs == fit_candidates(raw.copy())
    frozen = json.loads(json.dumps(configs))
    for config in frozen.values():
        full = transform(raw, config)
        # Removing, adding unrelated candidates and reordering never fits new parameters.
        np.testing.assert_array_equal(
            transform(raw[:, [49, 2, 1]], config), full[:, [49, 2, 1]]
        )
        np.testing.assert_array_equal(
            transform(np.concatenate([raw, raw[:, :2]], axis=1), config)[:, :50], full
        )


def test_entire_cosine_domain_monotonic_and_ranking(evidence):
    raw = evidence[0]
    configs = fit_candidates(raw)
    scores, metrics = compare(raw, configs)
    for name, config in configs.items():
        values = transform(np.linspace(-1, 1, 10001), config)
        assert np.isfinite(values).all() and values.min() >= 0 and values.max() <= 100
        assert (np.diff(values) >= 0).all()
        assert metrics[name]["ranking_inversions"] == 0
        assert metrics[name]["subset_invariant"]
        assert scores[name].shape == raw.shape


def test_piecewise_continuity_and_fixed_anchors(evidence):
    config = fit_candidates(evidence[0])["piecewise"]
    np.testing.assert_allclose(transform(config["knots"], config), config["anchors"])
    for knot in config["knots"]:
        left, right = transform([knot - 1e-10, knot + 1e-10], config)
        assert abs(left - right) < 1e-5


def test_sigmoid_anchor_and_extreme_numerical_stability(evidence):
    raw = evidence[0]
    config = fit_candidates(raw)["sigmoid"]
    np.testing.assert_allclose(
        transform(np.quantile(raw, [0.1, 0.9]), config), [10, 90]
    )
    np.testing.assert_array_equal(
        transform([-1, 0, 1], {"kind": "sigmoid", "midpoint": 0, "slope": 1e300}),
        [0, 50, 100],
    )


def test_tie_denominators_rounding_saturation_and_gaps():
    raw = np.array([[0.40001, 0.40002, 0.1, 0.05, 0]])
    scores = np.array([[1.04, 1.049, 0.8, 0.3, 0]])
    stats = summarize(raw, scores)
    assert ties([1, 1, 1, 2]) == 3
    assert stats["precision"]["exact"]["query_tied_pairs"] == [0]
    assert stats["precision"]["one_decimal"]["query_tied_pairs"] == [1]
    assert stats["precision"]["one_decimal"]["query_tied_pair_ratios"] == [0.1]
    assert stats["zero_count"] == 1 and stats["hundred_count"] == 0
    assert stats["le_one_count"] == 3 and sum(stats["histogram_counts_10point"]) == 5
    assert stats["top1_minus_top2"] == pytest.approx([0.009])
    assert stats["top1_minus_top5"] == [1.049]


@pytest.mark.parametrize(
    "value", [[], [np.nan], [np.inf], [-np.inf], [-1.0001], [1.0001]]
)
def test_invalid_cosine_rejected(value):
    with pytest.raises(ValueError):
        checked(value)


@pytest.mark.parametrize(
    "config",
    [
        {"kind": "linear", "lower": 1, "upper": 1},
        {"kind": "linear", "lower": -2, "upper": 1},
        {"kind": "linear", "lower": 0, "upper": np.nan},
        {"kind": "piecewise", "knots": [0, 0], "anchors": [0, 100]},
        {"kind": "piecewise", "knots": [0, 0.5], "anchors": [100, 0]},
        {"kind": "sigmoid", "midpoint": 0, "slope": 0},
        {"kind": "sigmoid", "midpoint": np.inf, "slope": 1},
        {"kind": "unknown"},
    ],
)
def test_invalid_parameters_rejected(config):
    with pytest.raises(ValueError):
        transform([0], config)


def test_degenerate_quantiles_rejected():
    with pytest.raises(ValueError, match="Degenerate"):
        fit_candidates(np.ones((16, 50)) * 0.2)


def test_rounding_is_explicit_half_even():
    np.testing.assert_array_equal(np.round([0.5, 1.5, 2.5]), [0, 2, 2])


def test_saved_json_csv_share_frozen_scores(evidence):
    raw, queries, samples, _, _ = evidence
    result = json.loads((OUTPUT / "comparison.json").read_text())
    scores, metrics = compare(raw, result["parameters"])
    assert result["metrics"] == metrics
    with (OUTPUT / "scores.csv").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 800
    assert len({(row["query_id"], row["sample_id"]) for row in rows}) == 800
    for row in rows:
        q = queries.index(row["query_id"])
        s = samples.index(row["sample_id"])
        assert float(row["raw_cosine"]) == raw[q, s]
        order = np.argsort(-raw[q], kind="stable").tolist()
        assert int(row["raw_rank"]) == order.index(s) + 1
        for name in scores:
            assert float(row[name]) == scores[name][q, s]


def test_outside_observed_range_uses_frozen_function(evidence):
    configs = fit_candidates(evidence[0])
    for name in ["baseline", "quantile_linear", "piecewise", "theoretical_linear"]:
        np.testing.assert_array_equal(transform([-1, 1], configs[name]), [0, 100])
    value = transform([-1, 1], configs["sigmoid"])
    assert 0 < value[0] < value[1] < 100
