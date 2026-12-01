from arb.matching.teams import canonical, same_team


def test_pro_aliases():
    assert canonical("Chicago Bears", "NFL") == ("Chicago Bears", 1.0)
    assert canonical("CHI", "NFL")[0] == "Chicago Bears"
    assert canonical("LA Lakers", "NBA")[0] == "Los Angeles Lakers"
    assert canonical("Chicago WS", "MLB")[0] == "Chicago White Sox"
    assert canonical("Montréal Canadiens", "NHL")[0] == "Montreal Canadiens"
    assert canonical("Philadelphia Sixers", "NBA")[0] == "Philadelphia 76ers"


def test_ambiguous_city_not_auto_matched():
    assert canonical("Los Angeles", "NBA")[1] < 1.0
    assert same_team("Chicago Cubs", "Chicago White Sox", "MLB") == 0.0


def test_same_team():
    assert same_team("Bears", "Chicago Bears", "NFL") == 1.0
    assert same_team("Duke Blue Devils", "Duke", "NCAAB") >= 0.85
