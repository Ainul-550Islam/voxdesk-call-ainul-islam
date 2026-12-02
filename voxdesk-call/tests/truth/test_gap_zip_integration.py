import hashlib
import json
import zipfile
from scripts.make_due_diligence_pack import build_due_diligence_zip, generate_known_limitations
from tests.truth.gap_draft_helpers import gap_doc, setup_gap_root


def test_synthetic_pack_contains_unlisted_scan_and_matching_hash(tmp_path):
    setup_gap_root(tmp_path, 'status_code=501 # private_example\n')
    generate_known_limitations(tmp_path, [], repo_stats={})
    archive, _ = build_due_diligence_zip(tmp_path, '2026-11-27')
    with zipfile.ZipFile(archive) as z:
        data = z.read('docs/DUE_DILIGENCE/KNOWN_LIMITATIONS.md')
        manifest = json.loads(z.read('PACK_MANIFEST.json'))
        entry = next(e for e in manifest['files'] if e['path'] == 'docs/DUE_DILIGENCE/KNOWN_LIMITATIONS.md')
    assert data == gap_doc(tmp_path).read_bytes()
    assert entry['sha256'] == hashlib.sha256(data).hexdigest()
    assert b'unlisted: **1**' in data
    assert b'private_example' not in data
