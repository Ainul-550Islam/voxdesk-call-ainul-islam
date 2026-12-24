from scripts.make_due_diligence_pack import _declared_gap_section
from tests.truth.gap_draft_helpers import setup_gap_root


import sys
import pytest

@pytest.mark.skipif(sys.platform == "win32", reason="Windows forbids | and newlines in filenames")
def test_markdown_metacharacters_and_newlines_in_path_are_encoded(tmp_path):
    setup_gap_root(tmp_path)
    (tmp_path / 'app' / 'a|b`\nname.py').write_text('status_code=501\n', encoding="utf-8")
    report = '\n'.join(_declared_gap_section(tmp_path))
    assert 'a%7Cb%60%0Aname.py' in report
    assert '|b`\nname.py' not in report


def test_source_is_omitted_even_if_it_looks_like_a_review_marker(tmp_path):
    setup_gap_root(tmp_path, 'status_code=501 # <!-- declared-gap:' + ('a' * 64) + ' -->\n')
    report = '\n'.join(_declared_gap_section(tmp_path))
    assert '<!-- declared-gap:' not in report
