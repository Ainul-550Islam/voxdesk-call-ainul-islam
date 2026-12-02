from tests.truth.gap22_support import report, review, tree


def test_changed_or_moved_line_must_be_reviewed_again(tmp_path):
    app, doc, allow = tree(tmp_path, 'raise HTTPException(501)\n')
    review(doc, report(tmp_path, doc, allow)["findings"][0])
    assert report(tmp_path, doc, allow)["ok"]
    (app / "sample.py").write_text('\nraise HTTPException(501)\n', encoding="utf-8")
    assert report(tmp_path, doc, allow)["unlisted_count"] == 1
    (app / "sample.py").write_text('raise HTTPException(501, detail="x")\n', encoding="utf-8")
    assert report(tmp_path, doc, allow)["unlisted_count"] == 1


def test_review_for_one_file_does_not_cover_another(tmp_path):
    app, doc, allow = tree(tmp_path, 'raise HTTPException(501)\n')
    review(doc, report(tmp_path, doc, allow)["findings"][0])
    (app / "other.py").write_text('raise HTTPException(501)\n', encoding="utf-8")
    assert report(tmp_path, doc, allow)["unlisted_count"] == 1
