"""Offline mathematical checks; no inference, audio download or semantic labels."""

import copy
import csv
import json
import math
import shutil
from fractions import Fraction

import numpy as np
import pytest

from scripts.matching.compare_similarity_transforms import (
    INPUT,
    OUTPUT,
    checked,
    compare,
    fit_candidates,
    load_evidence,
    reference_cosines,
    sha,
    summarize,
    ties,
    transform,
    validate_cosines,
)


@pytest.fixture(scope="module")
def evidence():
    return load_evidence()


def test_original_npz_raw_ranking_and_baseline(evidence):
    raw, queries, samples, hashes, numerical = evidence
    assert raw.shape == (16, 50) and len(queries) == 16 and len(samples) == 50
    assert len(hashes) == 7
    assert numerical["max_float64_reference_delta"] <= 1e-7
    assert numerical["conservative_float64_roundoff_bound"] < 1e-12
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


def test_coordinated_sub_tolerance_raw_edit_rejected_by_original_hash(tmp_path):
    shutil.copytree(INPUT, tmp_path / "evidence")
    path = tmp_path / "evidence/artifacts/calibration-v1-raw-cosine.json"
    data = json.loads(path.read_text())
    data["cosine_matrix"][0][0] += 1e-10
    for result in data["rankings"][0]["descending"]:
        if result["sample_id"] == data["sample_ids"][0]:
            result["raw_cosine"] = data["cosine_matrix"][0][0]
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="Original raw evidence SHA"):
        load_evidence(tmp_path / "evidence")


def test_binary64_reference_known_cosines():
    reference, bound = reference_cosines(
        np.array([[1.0, 0.0], [0.0, 1.0]]), np.array([[3.0, 4.0]])
    )
    np.testing.assert_array_equal(reference, [[0.6, 0.8]])
    assert 0 < bound < 1e-13


def test_float32_blas_is_diagnostic_not_acceptance(monkeypatch, evidence):
    audio = np.load(INPUT / "artifacts/calibration-v1-audio-embeddings.npz")[
        "embeddings"
    ]
    text = np.load(INPUT / "artifacts/calibration-v1-text-embeddings.npz")["embeddings"]
    original_norm = np.linalg.norm
    monkeypatch.setattr(
        np.linalg,
        "norm",
        lambda *args, **kwargs: original_norm(*args, **kwargs) * 1.00001,
    )
    diagnostics = validate_cosines(evidence[0], audio, text)
    assert diagnostics["max_current_float32_blas_delta_diagnostic_only"] > 1e-7
    assert diagnostics["max_float64_reference_delta"] < 1e-7


def test_raw_numeric_corruption_rejected_before_hash(evidence):
    audio = np.load(INPUT / "artifacts/calibration-v1-audio-embeddings.npz")[
        "embeddings"
    ]
    text = np.load(INPUT / "artifacts/calibration-v1-text-embeddings.npz")["embeddings"]
    corrupted = evidence[0].copy()
    corrupted[0, 0] += 1e-5
    with pytest.raises(ValueError, match="Raw cosine reproduction mismatch"):
        validate_cosines(corrupted, audio, text)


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


# Saved results used to be compared exactly (tolerance 0). Sigmoid scores and
# domain min/max depend on np.exp, whose rounding varies with NumPy CPU dispatch.
# Only they now use abs(actual - stored) <= 5 * eps * abs(stored), atol=0.
# This acceptance limit is calculated under the stated assumptions. It is not a
# mathematical bound for every CPU. Its parts add up to 4.9185 eps:
# - Measured, 1.4185 eps: largest relative error of the 800 fixed saved scores
#   against a decimal sigmoid of the same binary64 z. Domain min is 0.1887 eps
#   and max is 0.5809 eps, so the same limit covers them.
# - Assumed, 2 eps: each recomputed exp is within 2 ULP, and the sigmoid does not
#   amplify relative tail error. The largest measured error, 1.4793 ULP, supports
#   this but does not prove it. Binary64 z is also assumed to be the same on all
#   platforms (no FMA contraction).
# - Analytical, 1.5 eps: three roundings (add, divide, *100), assuming IEEE
#   binary64 round-to-nearest.
# The remaining 0.08 eps is far larger than the neglected eps**2 terms.
EPS = 2**-52
SIGMOID_RTOL = Fraction(5, 2**52)
DOMAIN_KEYS = {"domain_check", "subset_invariant"}
SAVED_SHA256 = {
    "comparison.json": "0475b3cafbe779b16e6fa2572fcb41a13db753179d8917fb652e1108ba744b16",
    "scores.csv": "5d25dde02310555b5a385897229376c626fdcbd7f8eb76d44d2119b6003e7ae4",
}


def check_saved_bytes(folder):
    for name, expected in SAVED_SHA256.items():
        assert sha(folder / name) == expected, f"{name}: SHA mismatch"


def check_sigmoid_close(stored, actual, label):
    stored, actual = np.asarray(stored), np.asarray(actual)
    assert stored.dtype == actual.dtype == np.float64, f"{label}: not float64"
    assert stored.shape == actual.shape, f"{label}: shape mismatch"
    finite = np.isfinite(stored).all() and np.isfinite(actual).all()
    assert finite, f"{label}: non-finite"
    # Exact arithmetic: a float64 limit can round up and accept one ULP too many.
    for old, new in zip(stored.ravel().tolist(), actual.ravel().tolist()):
        old, new = Fraction(old), Fraction(new)
        close = abs(new - old) <= SIGMOID_RTOL * abs(old)
        assert close, f"{label}: outside sigmoid limit"


def check_exact(stored, actual, label):
    assert np.array_equal(stored, actual), f"{label}: value mismatch"


def check_tree(stored, actual, label, check_float=check_exact):
    """Compare structure, types and every non-float leaf exactly."""
    assert type(stored) is type(actual), f"{label}: type mismatch"
    if isinstance(stored, dict):
        assert stored.keys() == actual.keys(), f"{label}: keys mismatch"
        for key in stored:
            check_tree(stored[key], actual[key], f"{label}.{key}", check_float)
    elif isinstance(stored, list):
        assert len(stored) == len(actual), f"{label}: length mismatch"
        for index, pair in enumerate(zip(stored, actual)):
            check_tree(*pair, f"{label}.{index}", check_float)
    elif isinstance(stored, float):
        check_float(stored, actual, label)
    else:
        check_exact(stored, actual, label)


def read_saved_scores(evidence, rows, names):
    raw, queries, samples, _, _ = evidence
    assert len(rows) == 800
    assert len({(row["query_id"], row["sample_id"]) for row in rows}) == 800
    stored = {name: np.empty(raw.shape) for name in names}
    for row in rows:
        q = queries.index(row["query_id"])
        s = samples.index(row["sample_id"])
        assert float(row["raw_cosine"]) == raw[q, s]
        order = np.argsort(-raw[q], kind="stable").tolist()
        assert int(row["raw_rank"]) == order.index(s) + 1
        for name in names:
            stored[name][q, s] = float(row[name])
    return stored


def check_scores(stored, scores):
    for name in scores:
        check = check_sigmoid_close if name == "sigmoid" else check_exact
        check(stored[name], scores[name], f"scores.{name}")


def check_saved_metrics(raw, stored_scores, saved_metrics):
    # Derived statistics get no tolerance: saved scores must reproduce them exactly.
    derived = {
        name: {key: value for key, value in values.items() if key not in DOMAIN_KEYS}
        for name, values in saved_metrics.items()
    }
    expected = {name: summarize(raw, values) for name, values in stored_scores.items()}
    check_tree(derived, expected, "saved")


def check_domain(saved_metrics, metrics):
    assert saved_metrics.keys() == metrics.keys(), "domain: keys mismatch"
    for name in metrics:
        stored, actual = (
            {key: value for key, value in source[name].items() if key in DOMAIN_KEYS}
            for source in (saved_metrics, metrics)
        )
        # min and max are the only floats here.
        check_float = check_sigmoid_close if name == "sigmoid" else check_exact
        check_tree(stored, actual, f"domain.{name}", check_float)


def check_recomputed_metrics(saved_metrics, metrics):
    assert saved_metrics.keys() == metrics.keys(), "recomputed: keys mismatch"
    for name in metrics:
        stored, actual, label = saved_metrics[name], metrics[name], f"recomputed.{name}"
        if name != "sigmoid":
            check_tree(stored, actual, label)
            continue
        # Other sigmoid floats are covered elsewhere: check_scores limits the score
        # difference, check_saved_metrics ties saved floats to saved scores exactly,
        # and check_domain covers min/max. Tie ratios come only from integers.
        check_tree(stored, actual, label, check_float=lambda *_: None)
        for precision, values in stored["precision"].items():
            check_tree(
                values["query_tied_pair_ratios"],
                actual["precision"][precision]["query_tied_pair_ratios"],
                f"{label}.precision.{precision}.query_tied_pair_ratios",
            )


def check_saved_values(evidence, saved, scores, metrics):
    stored_scores = read_saved_scores(evidence, saved["rows"], scores)
    saved_metrics = saved["result"]["metrics"]
    check_scores(stored_scores, scores)
    check_saved_metrics(evidence[0], stored_scores, saved_metrics)
    check_domain(saved_metrics, metrics)
    check_recomputed_metrics(saved_metrics, metrics)


@pytest.fixture(scope="module")
def saved():
    with (OUTPUT / "scores.csv").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    return {
        "result": json.loads((OUTPUT / "comparison.json").read_text()),
        "rows": rows,
    }


def test_saved_json_csv_share_frozen_scores(evidence, saved):
    check_saved_bytes(OUTPUT)
    scores, metrics = compare(evidence[0], saved["result"]["parameters"])
    check_saved_values(evidence, saved, scores, metrics)


@pytest.mark.parametrize("name", SAVED_SHA256)
def test_saved_byte_tampering_rejected(tmp_path, name):
    for filename in SAVED_SHA256:
        shutil.copy(OUTPUT / filename, tmp_path / filename)
    check_saved_bytes(tmp_path)
    (tmp_path / name).write_bytes((tmp_path / name).read_bytes() + b" ")
    with pytest.raises(AssertionError, match=f"{name}: SHA mismatch"):
        check_saved_bytes(tmp_path)


@pytest.mark.parametrize("toward", [None, np.inf, -np.inf])
def test_saved_values_accept_libm_exp_and_one_ulp_shift(
    monkeypatch, evidence, saved, toward
):
    calls = []

    # Start from libm, not this CPU's np.exp dispatch.
    def libm_exp(values):
        calls.append(values.shape)
        result = np.array([math.exp(x) for x in values.flat], dtype=values.dtype)
        result = result.reshape(values.shape)
        return result if toward is None else np.nextafter(result, toward)

    with monkeypatch.context() as patch:
        patch.setattr(np, "exp", libm_exp)
        scores, metrics = compare(evidence[0], saved["result"]["parameters"])
    assert calls == [(16, 50), (10001,), (16, 25)]
    check_saved_values(evidence, saved, scores, metrics)


@pytest.mark.parametrize("toward", [np.inf, -np.inf])
def test_sigmoid_limit_accepts_last_inside_and_rejects_first_outside(saved, toward):
    domain = saved["result"]["metrics"]["sigmoid"]["domain_check"]
    # The limit for 1.0 is exactly representable. For rounding_case it is just
    # under 6 ULP, but 5 * eps * value rounds to 6 ULP in float64.
    rounding_case = ((6 * 2**52 - 1) // 5) / 2**52
    values = [float(row["sigmoid"]) for row in saved["rows"]]
    for stored in [*values, domain["min"], domain["max"], 1.0, rounding_case]:
        limit = Fraction(5, 2**52) * Fraction(stored)
        inside, outside = stored, float(np.nextafter(stored, toward))
        while abs(Fraction(outside) - Fraction(stored)) <= limit:
            inside, outside = outside, float(np.nextafter(outside, toward))
        assert inside != stored
        check_sigmoid_close(stored, inside, "boundary")
        with pytest.raises(AssertionError, match="boundary: outside sigmoid limit"):
            check_sigmoid_close(stored, outside, "boundary")


def tampered(data, path, change):
    data = copy.deepcopy(data)
    target = data
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = change(target[path[-1]])
    return data


def next_up(value):
    return float(np.nextafter(float(value), np.inf))


def shift_16_eps(value):
    return float(value) * (1 + 16 * EPS)


def shift_parameter(value):
    return value * (1 + 1e-13)


METRICS = ("result", "metrics")
DOMAIN = (*METRICS, "sigmoid", "domain_check")
PARAMETERS = ("result", "parameters", "sigmoid")
SCORE_ERROR = "scores.sigmoid: outside sigmoid limit"


@pytest.mark.parametrize(
    "path, change, message",
    [
        (("rows", 0, "sigmoid"), shift_16_eps, SCORE_ERROR),
        ((*PARAMETERS, "slope"), shift_parameter, SCORE_ERROR),
        ((*PARAMETERS, "midpoint"), shift_parameter, SCORE_ERROR),
        *[
            (
                ("rows", 0, "sigmoid"),
                lambda _, bad=bad: bad,
                "scores.sigmoid: non-finite",
            )
            for bad in ["nan", "inf", "-inf"]
        ],
        *[
            (("rows", 0, name), next_up, f"scores.{name}: value mismatch")
            for name in [
                "baseline",
                "theoretical_linear",
                "quantile_linear",
                "piecewise",
            ]
        ],
        (
            (*METRICS, "sigmoid", "zero_count"),
            lambda value: value + 1,
            "saved.sigmoid.zero_count: value mismatch",
        ),
        ((*METRICS, "sigmoid", "mean"), next_up, "saved.sigmoid.mean: value mismatch"),
        *[
            ((*DOMAIN, key), change, f"domain.sigmoid.domain_check.{key}: {reason}")
            for key in ["min", "max"]
            for change, reason in [
                (shift_16_eps, "outside sigmoid limit"),
                (lambda _: float("nan"), "non-finite"),
                (lambda _: float("inf"), "non-finite"),
            ]
        ],
        (
            (*DOMAIN, "flat_steps"),
            lambda value: value + 1,
            "domain.sigmoid.domain_check.flat_steps: value mismatch",
        ),
        (
            (*DOMAIN, "grid_points"),
            float,
            "domain.sigmoid.domain_check.grid_points: type mismatch",
        ),
        (
            DOMAIN,
            lambda value: {**value, "extra": 0},
            "domain.sigmoid.domain_check: keys mismatch",
        ),
        (
            (*METRICS, "sigmoid", "subset_invariant"),
            lambda value: not value,
            "domain.sigmoid.subset_invariant: value mismatch",
        ),
        (
            (*METRICS, "baseline", "domain_check", "max"),
            next_up,
            "domain.baseline.domain_check.max: value mismatch",
        ),
    ],
)
def test_saved_value_tampering_rejected(evidence, saved, path, change, message):
    changed = tampered(saved, path, change)
    scores, metrics = compare(evidence[0], changed["result"]["parameters"])
    with pytest.raises(AssertionError, match=message):
        check_saved_values(evidence, changed, scores, metrics)


@pytest.mark.parametrize(
    "path, change, message",
    [
        (("sigmoid", "histogram_counts_10point", 0), lambda x: x + 1, "value"),
        (("sigmoid", "mean"), int, "type"),
        (
            ("sigmoid", "precision", "integer", "query_tied_pair_ratios", 0),
            next_up,
            "value",
        ),
        (("piecewise", "mean"), next_up, "value"),
    ],
)
def test_recomputed_metric_tampering_rejected(evidence, saved, path, change, message):
    # Called directly because check_saved_metrics would reject these edits first.
    _, metrics = compare(evidence[0], saved["result"]["parameters"])
    changed = tampered(saved["result"]["metrics"], path, change)
    label = ".".join(map(str, ("recomputed", *path)))
    with pytest.raises(AssertionError, match=f"{label}: {message} mismatch"):
        check_recomputed_metrics(changed, metrics)


@pytest.mark.parametrize(
    "stored, actual, message",
    [
        (1.0, np.nan, "non-finite"),
        (1.0, np.inf, "non-finite"),
        (np.inf, np.inf, "non-finite"),
        (1, 1.0, "not float64"),
        (True, 1.0, "not float64"),
        ("1.0", 1.0, "not float64"),
        (1 + 0j, 1.0, "not float64"),
    ],
)
def test_sigmoid_limit_rejects_invalid_values(stored, actual, message):
    with pytest.raises(AssertionError, match=f"value: {message}"):
        check_sigmoid_close(stored, actual, "value")


def test_outside_observed_range_uses_frozen_function(evidence):
    configs = fit_candidates(evidence[0])
    for name in ["baseline", "quantile_linear", "piecewise", "theoretical_linear"]:
        np.testing.assert_array_equal(transform([-1, 1], configs[name]), [0, 100])
    value = transform([-1, 1], configs["sigmoid"])
    assert 0 < value[0] < value[1] < 100
