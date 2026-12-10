import os,sys
x=dict(os.environ)
for k in list(x):
 if k.endswith(('_KEY','_TOKEN','_SECRET','_PASSWORD')) or any(t in k for t in ('LIVE_', 'REAL_INTEGRATION', 'REAL_PROVIDER')) or k.startswith(('TWILIO_','TELNYX_','VONAGE_','OPENAI_','ANTHROPIC_','DEEPGRAM_','ELEVENLABS_','CARTESIA_','GOOGLE_API_','AZURE_OPENAI_','CC2_LIVE_')):x.pop(k,None)
x.update(DATABASE_URL='postgresql+asyncpg://user@/voxdesk_part1_tests?host=/home/user/.local/voxdesk-part1-postgres/socket&port=55432',REDIS_URL='redis://127.0.0.1:56379/0',VOXDESK_REAL_INTEGRATION='0',VOXDESK_LIVE_TESTS='0',LIVE_PROOF_ENABLED='0',VOXDESK_CHAOS_STACK='0',TZ='UTC',PYTHONUNBUFFERED='1')
os.execve(sys.executable,[sys.executable,'-m','pytest',*sys.argv[1:]],x)
