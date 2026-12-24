from tests.truth.gap22_support import report, review, tree


def test_overlapping_rules_need_two_separate_records(tmp_path):
    _, doc, allow = tree(tmp_path, 'raise HTTPException(501, detail="UNSUPPORTED_CAPABILITY")\n')
    first = report(tmp_path, doc, allow)
    assert first["unlisted_count"] == 2
    review(doc, first["findings"][0])
    assert report(tmp_path, doc, allow)["unlisted_count"] == 1
    review(doc, first["findings"][1])
    assert report(tmp_path, doc, allow)["ok"]


def test_new_unlisted_line_still_fails_after_other_review(tmp_path):
    app, doc, allow = tree(tmp_path, 'raise HTTPException(501)\n')
    review(doc, report(tmp_path, doc, allow)["findings"][0])
    with (app / "sample.py").open("a", encoding="utf-8") as stream:
        stream.write('raise HTTPException(501)\n')
    r = report(tmp_path, doc, allow)
    assert not r["ok"] and r["unlisted_count"] == 1
