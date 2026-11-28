from pathlib import Path
import json,re,hashlib,subprocess,collections
O=Path(__file__).parent;R=O.parents[3];D=O.parent
x=json.loads((O/'inventory.json').read_text());checks={};bad=[]
for p in D.glob('*.md'):
 for f,n in re.findall(r'`([\w./-]+\.(?:py|html|js|mjs|css|json)):(\d+)`',p.read_text()):
  q=R/f
  if not q.exists() or int(n)>len(q.read_text(errors='replace').splitlines()):bad.append([p.name,f,n])
checks['citation_paths_and_line_bounds']=bad
checks['report_count']=len(list(D.glob('*.md')))
checks['javascript_hash_changes']=[j['file'] for j in x['javascript'] if hashlib.sha256((R/j['file']).read_bytes()).hexdigest()!=j['sha256']]
checks['measured_file_hash_changes']=[j['file'] for j in json.loads((O/'static-measurements.json').read_text())['assets'] if hashlib.sha256((R/j['file']).read_bytes()).hexdigest()!=j['sha256']]
before=set((O/'working-tree-status.txt').read_text().splitlines());after=set(subprocess.check_output(['git','status','--porcelain=v1'],cwd=R,text=True).splitlines())
checks['new_status_changes_outside_audit']=sorted(a for a in after-before if 'docs/react-migration/wp0/' not in a)
checks['removed_status_entries_outside_audit']=sorted(a for a in before-after if 'docs/react-migration/wp0/' not in a)
checks['source_route_buckets']=dict(collections.Counter('websocket' if p['file'].endswith('routing.py') else 'test/support URLconf' if p['file'].startswith('tests/') else 'uninstalled frozen URLconf' if p['file'].startswith('messaging.frozen/') else 'project HTTP URLconf' for p in x['routes']))
checks['empty_source_files']=[p['file'] for p in x['files'] if not p['bytes'] and p['file'].endswith(('.js','.html'))]
(O/'verification.json').write_text(json.dumps(checks,indent=2));print(json.dumps(checks,indent=2))
assert checks['report_count']==12 and not bad and not checks['javascript_hash_changes'] and not checks['measured_file_hash_changes'] and not checks['new_status_changes_outside_audit'] and not checks['removed_status_entries_outside_audit']
