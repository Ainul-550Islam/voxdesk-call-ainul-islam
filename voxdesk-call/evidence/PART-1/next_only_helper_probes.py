from pathlib import Path
import tempfile,json,sys
sys.path.insert(0,str(Path.cwd()))
from scripts import audit_missing_files as a
with tempfile.TemporaryDirectory() as d:
 r=Path(d);(r/'dashboard-next').mkdir();(r/'dashboard-next/package.json').write_text('{"scripts": {"test": "vitest run"}}')
 a.ROOT=r;a.findings.clear();a.audit_frontend();assert a.findings==[],a.findings
 (r/'dashboard-next/package.json').unlink();a.audit_frontend();assert any(x['where']=='dashboard-next/package.json' and x['detail']=='package.json missing' for x in a.findings)
print('PASS: absent retired manifest is not required; absent canonical manifest still fails the audit')
