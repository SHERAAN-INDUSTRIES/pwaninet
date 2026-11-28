from pathlib import Path
import json,gzip,time,statistics,hashlib
O=Path(__file__).parent;R=O.parents[3];x=json.loads((O/'inventory.json').read_text())
rows=[]
for name in ['templates/base.html','static/js/pwanimate/pwanimate-chat.js','static/js/video-manager.js','static/js/chat/ui/renderer.js','static/css/custom.css','static/css/pwanimate/pwanimate.css','static/vendor/livekit/livekit-client.esm.mjs','documents/static/vendor/pdfjs/pdf.worker.min.js']:
 p=R/name;b=p.read_bytes();rows.append({'file':name,'bytes':len(b),'gzip_bytes':len(gzip.compress(b,mtime=0)),'lines':len(b.splitlines()),'sha256':hashlib.sha256(b).hexdigest()})
result={'method':'Raw source bytes and Python gzip default compression; no HTTP transfer/latency measurement.','assets':rows,'javascript_bytes':sum(q['bytes'] for q in x['javascript']),'css_bytes':sum(q['bytes'] for q in x['files'] if q['file'].endswith('.css'))}
(O/'static-measurements.json').write_text(json.dumps(result,indent=2));print(json.dumps(result,indent=2))
