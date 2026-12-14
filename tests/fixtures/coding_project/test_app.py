from app import add_score


def test_add_score_levels():
    assert add_score(0, 1, level=1) == 100
    assert add_score(100, 4, level=3) == 2500
