import json
from types import SimpleNamespace

import pytest

from scripts.experiments import validate_canonical95_text_search as tool


def row(rank, music, cosine):
    return SimpleNamespace(rank=rank, music_id=music, raw_cosine=cosine)


def test_load_canonical_hashes_bytes_and_rejects_duplicates(tmp_path):
    path = tmp_path / 'c.json'
    path.write_text(json.dumps([{'text': 'jazz music'}, {'text': 'classical music'}]))
    sha, rows = tool.load_canonical(path)
    assert len(sha) == 64 and len(rows) == 2
    path.write_text(json.dumps([{'text': 'jazz music'}, {'text': 'jazz music'}]))
    with pytest.raises(ValueError):
        tool.load_canonical(path)


def test_check_ranking_accepts_independent_order():
    expected = {'a': 0.3, 'b': 0.2, 'c': 0.1}
    assert tool.check_ranking([row(1, 'a', 0.3), row(2, 'b', 0.2), row(3, 'c', 0.1)], expected) == []


def test_check_ranking_reports_each_problem():
    expected = {'a': 0.3, 'b': 0.2, 'c': 0.1}
    problems = tool.check_ranking([row(1, 'b', 0.2), row(3, 'a', 0.31)], expected)
    assert 'result_count 2 != 3' in problems
    assert 'rank_sequence' in problems
    assert 'not_descending' in problems
    assert 'cosine_mismatch 1' in problems
    assert 'top_set_differs_from_independent_order' in problems


def test_check_ranking_applies_top_limit():
    expected = {str(i): i / 1000 for i in range(5)}
    ordered = sorted(expected.items(), key=lambda item: -item[1])[:2]
    results = [row(rank, music, cosine) for rank, (music, cosine) in enumerate(ordered, start=1)]
    assert tool.check_ranking(results, expected, limit=2) == []


def test_summarize():
    assert tool.summarize([]) is None
    stats = tool.summarize([3.0, 1.0, 2.0])
    assert stats == {'n': 3, 'min': 1.0, 'p50': 2.0, 'p95': 3.0, 'max': 3.0}


def test_music_id_matches_existing_regression_test_format():
    assert tool.music_id(255) == '01890a5d-ac96-774b-8cce-0000000000ff'
