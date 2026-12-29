from pocketwin_bridge.matching import (
    Candidate,
    developer_in_text,
    normalize_title,
    pick_match,
    title_confidence,
)


def test_normalize_title_strips_forum_decorations():
    assert normalize_title("[Ren'Py] Post Nut Calamity [v0.4.2]") == "post nut calamity"
    assert normalize_title("Post Nut Calamity v0.4.2") == "post nut calamity"
    assert normalize_title("  POST   NUT calamity  ") == "post nut calamity"
    assert normalize_title("Post & Nut") == "post and nut"
    assert normalize_title("[Unity] [Completed] Game - Ch.2") == "game"
    assert normalize_title("") == ""


def test_same_name_with_extra_edition_words_is_not_auto_accepted():
    exact = Candidate("Post Nut Calamity [v0.4.2]", "https://f95zone.to/threads/1/")
    mods = Candidate("Post Nut Calamity Mods and Cheats", "https://f95zone.to/threads/2/")
    unrelated = Candidate("Unrelated Game", "https://f95zone.to/threads/3/")
    match = pick_match("Post Nut Calamity", [unrelated, mods, exact])
    assert match.accepted is True
    assert match.best is not None and match.best.url == exact.url
    assert match.confidence == 1.0
    assert len(match.alternatives) == 3


def test_ambiguous_or_unrelated_results_are_not_accepted():
    mods = Candidate("Post Nut Calamity Mods and Cheats", "https://f95zone.to/threads/2/")
    unrelated = Candidate("Unrelated Game", "https://f95zone.to/threads/3/")
    assert pick_match("Post Nut Calamity", [mods, unrelated]).accepted is False
    assert pick_match("Post Nut Calamity", []).best is None
    assert title_confidence("Post Nut Calamity", "Post Nut Calamity") == 1.0
    assert title_confidence("Post Nut Calamity", "Unrelated Game") < 0.6


def test_partial_title_is_a_weak_match_not_a_confirmed_one():
    match = pick_match(
        "Calamity",
        [Candidate("Post Nut Calamity", "https://f95zone.to/threads/1/")],
    )
    assert match.accepted is False
    assert match.confidence < 0.92


def test_manual_preferred_url_wins_over_title_ambiguity():
    candidates = [
        Candidate("Post Nut Calamity [v0.4.2]", "https://f95zone.to/threads/1/"),
        Candidate("Post Nut Calamity Mods", "https://f95zone.to/threads/2/"),
    ]
    match = pick_match(
        "Post Nut Calamity",
        candidates,
        preferred_url="https://f95zone.to/threads/2/",
    )
    assert match.accepted
    assert match.best is not None and match.best.url.endswith("/2/")


def test_duplicate_candidates_and_developer_hint():
    duplicate = Candidate("Post Nut Calamity", "https://f95zone.to/threads/1/")
    match = pick_match("Post Nut Calamity", [duplicate, duplicate])
    assert len(match.alternatives) == 1
    assert developer_in_text("Neat Games", "Developer:\nNeat Games\nVersion: 1")
    assert not developer_in_text("Neat Games", "Developer:\nSomeone Else")
