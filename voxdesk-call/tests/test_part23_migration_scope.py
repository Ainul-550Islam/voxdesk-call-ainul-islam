"""Source head and historical database evidence must stay distinguishable."""
from pathlib import Path
import json

from alembic.config import Config
from alembic.script import ScriptDirectory

ROOT = Path(__file__).resolve().parents[1]


def test_source_head_matches_recorded_stats_and_status():
    cfg = Config(str(ROOT / 'alembic.ini'))
    cfg.set_main_option('script_location', str(ROOT / 'alembic'))
    heads = ScriptDirectory.from_config(cfg).get_heads()
    stats = json.loads((ROOT / 'docs/STATS.json').read_text(encoding="utf-8"))
    assert len(heads) == 1 and stats['alembic_head'] == heads[0]
    assert f'`{heads[0]}`' in (ROOT / 'FINAL_STATUS.md').read_text(encoding="utf-8")
    # Present only after a head-only refresh; a full regeneration measures everything.
    if 'partial_refresh_note' in stats:
        assert 'Only the Alembic head' in stats['partial_refresh_note']


def test_parity_evidence_has_a_historical_scope():
    evidence = (ROOT / 'docs/PART19_SCHEMA_DRIFT.md').read_text(encoding="utf-8")
    readme = (ROOT / 'docs/DUE_DILIGENCE/README.md').read_text(encoding="utf-8")
    assert 'does not establish parity at the newer head' in evidence
    assert 'not this newer head' in readme
    assert 'not recovered historical files' in evidence
