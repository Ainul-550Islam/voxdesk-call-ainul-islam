# Deliberate fake upstream: proxy-routing probe only, NOT live API functionality.
from http.server import BaseHTTPRequestHandler,HTTPServer
import json
class H(BaseHTTPRequestHandler):
 def do_GET(self):
  body=json.dumps({'test_only':'LIVE_FAKE route probe; not an API implementation','path':self.path,'upgrade':self.headers.get('Upgrade'),'forwarded_host':self.headers.get('X-Forwarded-Host')}).encode();self.send_response(418);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
HTTPServer(('127.0.0.1',58001),H).serve_forever()
