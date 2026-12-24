import pytest
from tests.truth.gap22_support import report, tree


@pytest.mark.parametrize("source", [
    'raise HTTPException(501, detail="x")\n',
    'raise HTTPException ( 501 , detail="x")\n',
    'x = HTTPException(501)\n',
])
def test_positional_http_501_is_found(tmp_path, source):
    _, doc, allow = tree(tmp_path, source)
    r = report(tmp_path, doc, allow)
    assert not r["ok"] and r["unlisted_count"] == 1
    assert r["findings"][0]["rule"] == "http_exception_positional_501"


@pytest.mark.parametrize("code", [50, 500, 502, 5010, 1501])
def test_other_status_numbers_do_not_match(tmp_path, code):
    _, doc, allow = tree(tmp_path, f'raise HTTPException({code})\n')
    assert report(tmp_path, doc, allow)["findings_count"] == 0


def test_keyword_and_positional_forms_are_independent(tmp_path):
    _, doc, allow = tree(tmp_path, 'a = HTTPException(501)\nb = HTTPException(status_code=501)\n')
    assert {f["rule"] for f in report(tmp_path, doc, allow)["findings"]} == {
        "http_exception_positional_501", "status_code_501"}
