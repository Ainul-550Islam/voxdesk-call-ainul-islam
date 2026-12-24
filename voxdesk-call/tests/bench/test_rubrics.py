from pathlib import Path
import pytest
from bench.scoring.judges import SKILLS, load_rubric


ROOT = Path(__file__).resolve().parents[2]


def test_four_versioned_rubrics_load_with_nonempty_criteria():
    rubrics = [load_rubric(p) for p in sorted((ROOT / 'bench/scoring/rubrics').glob('*.yaml'))]
    assert {r.skill for r in rubrics} == SKILLS
    assert all(r.version == 'v1.0.0' and r.criteria for r in rubrics)


def test_unknown_fields_bad_skill_and_empty_criteria_fail(tmp_path):
    file = tmp_path / 'rubric.yaml'
    for text in (
        'schema: voxdesk.judge_rubric/v1\nskill: grounding\nversion: v1\ninstructions: ok\ncriteria: [x]\nextra: true\n',
        'schema: voxdesk.judge_rubric/v1\nskill: unknown\nversion: v1\ninstructions: ok\ncriteria: [x]\n',
        'schema: voxdesk.judge_rubric/v1\nskill: grounding\nversion: v1\ninstructions: ok\ncriteria: []\n',
    ):
        file.write_text(text, encoding="utf-8")
        with pytest.raises(ValueError):
            load_rubric(file)
