from pathlib import Path
from scripts.scan_declared_gaps import collect_report

ROOT = Path(__file__).resolve().parents[2]


def test_curated_current_matches_and_specific_critical_disclosures():
    doc = ROOT / 'docs/DUE_DILIGENCE/KNOWN_LIMITATIONS.md'
    allow = ROOT / 'scripts/declared_gaps_allowlist.json'
    r = collect_report(ROOT, doc, allow)
    assert r['complete'] and r['ok'] and r['unlisted_count'] == 0
    text = doc.read_text(encoding='utf-8')
    for phrase in ('QMS network transports remain unavailable',
                   'Telnyx WhatsApp is unavailable',
                   'Automatic transfer retry for live provider calls is unsupported',
                   'negotiated audio is not routed to an agent',
                   'Redis rate limiter is unavailable'):
        assert phrase in text
    assert all(item['disposition'] == 'documented' for item in r['findings'])
