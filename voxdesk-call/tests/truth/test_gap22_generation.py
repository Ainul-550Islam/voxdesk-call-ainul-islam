from scripts.make_due_diligence_pack import _declared_gap_section
from tests.truth.gap22_support import report, review, tree


def test_generator_preserves_reviews_but_does_not_approve_new_finding(tmp_path):
    app, doc, allow = tree(tmp_path, 'raise HTTPException(501)\n')
    item = report(tmp_path, doc, allow)["findings"][0]
    review(doc, item, "Named specific limitation remains unavailable")
    with (app / "sample.py").open("a", encoding="utf-8") as stream:
        stream.write('raise HTTPException(501)\n')
    section = '\n'.join(_declared_gap_section(tmp_path))
    assert f"<!-- declared-gap:{item['id']} -->" in section
    new_item = report(tmp_path, doc, allow)["findings"][1]
    assert f"<!-- declared-gap:{new_item['id']} -->" not in section
    assert 'unlisted: **1**' in section
    doc.write_text(section, encoding="utf-8")
    assert report(tmp_path, doc, allow)["unlisted_count"] == 1
    section2 = '\n'.join(_declared_gap_section(tmp_path))
    assert section2.count(f"<!-- declared-gap:{item['id']} -->") == 1
