from pipeline.build import Renderer, wrap_words


def test_wrap_words():
    assert wrap_words("Flexi Cap", 15) == ["Flexi Cap"]
    assert wrap_words("Aditya Birla Sun Life", 13) == ["Aditya Birla", "Sun Life"]
    assert wrap_words("Banking and PSU Debt Scheme Plus", 12) == ["Banking and", "PSU Debt Sch…"]   # 2 lines, cut


def test_chart_has_twelve_houses():
    assert len(Renderer.KUNDLI_SPOTS) == 12
