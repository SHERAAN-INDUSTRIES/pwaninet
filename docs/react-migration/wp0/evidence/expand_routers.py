"""Offline router reconstruction. Imports DRF only; never imports project settings/apps/views."""
from pathlib import Path
import ast,json
from django.conf import settings
settings.configure(SECRET_KEY='audit-only-not-a-runtime-key',INSTALLED_APPS=[],REST_FRAMEWORK={})
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.routers import DefaultRouter
O=Path(__file__).parent;R=O.parents[3]; data=json.loads((O/'inventory.json').read_text())
def module_imports(f):
 t=ast.parse((R/f).read_text()); im={}
 for n in t.body:
  if isinstance(n,ast.ImportFrom):
   base=n.module or '';pkg=f.rsplit('/',1)[0].replace('/','.')
   if n.level:base=pkg+('.'+base if base else '')
   for a in n.names:im[a.asname or a.name]=base+'.'+a.name
 return im
def noop(self,request,*args,**kwargs):pass
out=[]
for mount in data['mounts']:
 if mount['include']!='router.urls':continue
 router=DefaultRouter()
 for reg in data['routers']:
  if reg['file']!=mount['file']:continue
  im=module_imports(reg['file']);parts=reg['args'][1].split('.');target=im.get(parts[0],parts[0])+('.'+'.'.join(parts[1:]) if len(parts)>1 else '')
  file,name=target.rsplit('.',1);file=file.replace('.','/')+'.py'
  t=ast.parse((R/file).read_text());c=next(n for n in t.body if isinstance(n,ast.ClassDef) and n.name==name)
  bases=[ast.unparse(b).split('.')[-1] for b in c.bases];base=viewsets.ReadOnlyModelViewSet if 'ReadOnlyModelViewSet' in bases else viewsets.ModelViewSet
  attrs={'__module__':'audit_stub'}
  for node in c.body:
   if isinstance(node,ast.Assign):
    for a in node.targets:
     if isinstance(a,ast.Name) and a.id in ('lookup_field','lookup_url_kwarg','lookup_value_regex','http_method_names'):
      attrs[a.id]=ast.literal_eval(node.value)
   if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)):
    for dec in node.decorator_list:
     if isinstance(dec,ast.Call) and ast.unparse(dec.func)=='action':
      kw={k.arg:ast.literal_eval(k.value) for k in dec.keywords if k.arg in ('detail','methods','url_path','url_name')}
      def fn(self,request,*args,**kwargs):pass
      fn.__name__=node.name;attrs[node.name]=action(**kw)(fn)
  cls=type(name,(base,),attrs);router.register(reg['args'][0],cls,basename=reg['args'][0])
 for p in router.urls:
  callback=p.callback
  out.append(dict(mount=mount['full_route'],pattern=str(p.pattern),view=getattr(getattr(callback,'cls',None),'__name__',str(callback)),actions=getattr(callback,'actions',{}),name=p.name,source=f"{mount['file']}:{mount['line']}"))
(O/'router-patterns.json').write_text(json.dumps(out,indent=2));print('Reconstructed DRF patterns:',len(out));print('Unique non-format logical patterns:',sum('.(?P<format>' not in x['pattern'] for x in out))
