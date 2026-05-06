from stats import mean


def test_mean_ignores_none_values():
    assert mean([1, None, 3]) == 2


def test_mean_raises_for_no_numeric_values():
    try:
        mean([None])
    except ValueError as exc:
        assert "numeric value" in str(exc)
    else:
        raise AssertionError("Expected ValueError")
