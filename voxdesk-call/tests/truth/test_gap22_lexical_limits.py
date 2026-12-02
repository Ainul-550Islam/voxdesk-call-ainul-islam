from tests.truth.gap22_support import report, tree


def test_comment_and_string_are_matches_not_proof_of_executable_gap(tmp_path):
    _, doc, allow = tree(tmp_path, '# HTTPException(501) mentioned in a comment\ntext = "HTTPException(501)"\n')
    r = report(tmp_path, doc, allow)
    assert r["findings_count"] == 2 and not r["ok"]


def test_multiline_and_alias_are_documented_blind_spots(tmp_path):
    source = 'raise HTTPException(\n    501, detail="x"\n)\nraise Alias(501)\n'
    _, doc, allow = tree(tmp_path, source)
    r = report(tmp_path, doc, allow)
    assert r["findings_count"] == 0
    assert "multiline" in r["scope"] and "aliases" in r["scope"]
