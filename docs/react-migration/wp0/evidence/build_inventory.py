from pathlib import Path
import ast,re,json,hashlib,time,subprocess
R=Path(__file__).resolve().parents[4]; O=Path(__file__).parent
skip={'.git','.venv','venv','node_modules','staticfiles','media','private_media','.cache','.aider.tags.cache.v4','__pycache__','.pytest_cache','.secrets','.dev-services','repos','build','.gradle'}
t0=time.perf_counter(); files=sorted(p for p in R.rglob('*') if p.is_file() and not any(s in skip for s in p.relative_to(R).parts) and not str(p.relative_to(R)).startswith('docs/react-migration/wp0/'))
def rel(p):return str(p.relative_to(R))
def ref(p,n):return f'{rel(p)}:{n}'
texts={rel(p):p.read_text(errors='replace') for p in files if p.suffix in {'.py','.html','.js','.mjs','.css','.json','.ts','.txt'} and p.stat().st_size<5000000}
py={}; errors=[]
for f,s in texts.items():
 if f.endswith('.py'):
  try:py[f]=ast.parse(s)
  except SyntaxError as e:errors.append(f'{f}:{e.lineno}')
def val(n):
 try:return ast.literal_eval(n)
 except:return ast.unparse(n)
def resolve(expr,imports):
 s=ast.unparse(expr); a=s.split('.')[0];return imports.get(a,a)+s[len(a):]
routes=[]; imports_by={}
for f,t in py.items():
 im={}
 for n in ast.walk(t):
  if isinstance(n,ast.ImportFrom):
   pkg='.'.join(Path(f).with_suffix('').parts[:-1]); base=n.module or ''
   if n.level:base='.'.join(pkg.split('.')[:len(pkg.split('.'))-n.level+1]+([base] if base else []))
   for a in n.names:im[a.asname or a.name]=base+'.'+a.name
 imports_by[f]=im
 if not (f.endswith('urls.py') or f.endswith('routing.py')):continue
 for n in ast.walk(t):
  if isinstance(n,ast.Call) and ast.unparse(n.func) in ('path','re_path') and len(n.args)>1:
   expr=n.args[1]; include=None
   if isinstance(expr,ast.Call) and ast.unparse(expr.func)=='include' and expr.args:
    z=expr.args[0]; z=z.elts[0] if isinstance(z,(ast.Tuple,ast.List)) else z
    include=val(z)
   routes.append(dict(file=f,line=n.lineno,route=val(n.args[0]),view=resolve(expr,im),name=next((val(k.value) for k in n.keywords if k.arg=='name'),None),include=include))
mounts=[]
def expand(f,prefix='',stack=()):
 if f in stack:return
 for x in routes:
  if x['file']!=f:continue
  y=dict(x); y['full_route']=prefix+str(x['route']); y['mount_chain']=list(stack)+( [f] );mounts.append(y)
  if x['include'] and isinstance(x['include'],str):expand(x['include'].replace('.','/')+'.py',y['full_route'],stack+(f,))
expand('pwaninet/urls.py')
# Match each project callback to source declarations, including imported views.
def declaration(v):
 v=re.split(r'\.as_view\(|\.as_asgi\(',v)[0]
 parts=v.split('.')
 for i in range(len(parts)-1,0,-1):
  f='/'.join(parts[:i])+'.py'; name=parts[i]
  if f not in py:continue
  for n in ast.walk(py[f]):
   if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef)) and n.name==name:
    s='\n'.join(texts[f].splitlines()[max(0,n.lineno-8):n.end_lineno]); formats=[]
    for a,b in [('JsonResponse','JSON'),('Response(','DRF response'),('render(','HTML'),('StreamingHttpResponse','stream'),('FileResponse','file'),('redirect(','redirect'),('template_name','HTML template')]:
     if a in s:formats.append(b)
    return dict(source=f,view_line=n.lineno,view_end=n.end_lineno,formats=formats,auth_signals=sorted(set(re.findall(r'login_required|IsAuthenticated|IsAdminUser|AllowAny|permission_classes|authentication_classes|csrf_exempt|request\.user|LoginRequiredMixin|staff_member_required',s))))
 return {}
for x in mounts:x.update(declaration(x['view']))
templates=[]; js=[]; css=[]
for f,s in texts.items():
 lines=s.splitlines()
 if f.endswith('.html'):
  templates.append(dict(file=f,lines=len(lines),template=('templates' in Path(f).parts),legacy='messaging.frozen' in f,extends=re.findall(r'{%\s*extends\s+[\'"]([^\'"]+)',s),includes=re.findall(r'{%\s*include\s+[\'"]([^\'"]+)',s),hx=[dict(line=i,text=l.strip()[:500]) for i,l in enumerate(lines,1) if re.search(r'hx-(get|post|put|delete|patch|boost|push-url|target)',l)],scripts=re.findall(r'<script[^>]+src=[\'"]([^\'"]+)',s),static=re.findall(r'{%\s*static\s+[\'"]([^\'"]+)',s),inline_scripts=len(re.findall(r'<script(?![^>]*src=)',s))))
 if f.endswith(('.js','.mjs')):
  patterns={'DOM':r'querySelector|document\.|getElementById','HTMX':r'htmx[:.]','events':r'addEventListener','HTML injection':r'innerHTML|insertAdjacentHTML','globals':r'window\.','HTTP':r'fetch\(|XMLHttpRequest|axios','realtime':r'WebSocket|EventSource|text/event-stream|reader.read','media':r'\.play\(|Audio\(|MediaRecorder|getUserMedia','markdown/math':r'marked|DOMPurify|katex|MathJax','PDF':r'pdfjs|PDFViewer','icons':r'lucide|createIcons','storage':r'localStorage|indexedDB|caches\.'}
  signals={k:[i for i,l in enumerate(lines,1) if re.search(p,l)][:15] for k,p in patterns.items()}; signals={k:v for k,v in signals.items() if v}
  vendor=any(z in f for z in ('vendor/','.min.js','bootstrap.bundle','qrcode.min'))
  classification='obsolete candidate' if 'messaging.frozen' in f or '/test' in f else ('reusable dependency' if vendor else ('replaceable UI controller' if 'DOM' in signals or 'HTML injection' in signals else 'adaptable service'))
  js.append(dict(file=f,bytes=(R/f).stat().st_size,lines=len(lines),sha256=hashlib.sha256((R/f).read_bytes()).hexdigest(),classification=classification,signals=signals))
 if f.endswith('.css') or f.endswith('.html'):
  for i,l in enumerate(lines,1):
   if re.search(r'--[\w-]+\s*:|@media|@font-face|font-family\s*:|@keyframes|(?:transition|animation|border-radius|width|gap|padding)\s*:',l):css.append(dict(file=f,line=i,text=l.strip()[:800]))
apps=[]
for f,t in py.items():
 if f.endswith('/apps.py'):
  for n in ast.walk(t):
   if isinstance(n,ast.ClassDef):
    for a in n.body:
     if isinstance(a,ast.Assign) and any(isinstance(q,ast.Name) and q.id=='name' for q in a.targets):apps.append(dict(file=f,line=n.lineno,class_name=n.name,name=val(a.value)))
routers=[]
for f,t in py.items():
 if not f.endswith('urls.py'):continue
 for n in ast.walk(t):
  if isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute) and n.func.attr=='register':routers.append(dict(file=f,line=n.lineno,args=[val(q) for q in n.args]))
refs=[]
for f,s in texts.items():
 if not f.endswith(('.py','.html','.js','.mjs')):continue
 for i,l in enumerate(s.splitlines(),1):
  if re.search(r'https?://(?:cdn\.|unpkg|cdnjs|fonts\.google|cdn.jsdelivr)|context_processors|@register\.|register\.(filter|simple_tag|inclusion_tag)',l):refs.append(dict(file=f,line=i,text=l.strip()[:500]))
summary=dict(files_scanned=len(files),html_files=len(templates),template_html_files=sum(x['template'] for x in templates),javascript_files=len(js),css_files=sum(f.endswith('.css') for f in texts),app_configs=len(apps),url_declarations=len(routes),root_reachable_declarations=len(mounts),root_reachable_leaf_declarations=sum(not x['include'] for x in mounts),router_registrations=len(routers),parse_errors=errors,scan_seconds=round(time.perf_counter()-t0,3))
data=dict(summary=summary,apps=apps,routes=routes,mounts=mounts,routers=routers,templates=templates,javascript=js,design=css,dependencies_and_tags=refs,files=[dict(file=rel(p),bytes=p.stat().st_size) for p in files])
(O/'inventory.json').write_text(json.dumps(data,indent=2))
print(json.dumps(summary,indent=2))
