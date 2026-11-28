"""tools/export_api_inventory.py — runtime Django URL-resolver export.

Walks django.urls.get_resolver() and emits a JSON inventory of every
reachable route: path, route name, view identity, DRF viewset/actions,
permission/authentication classes where introspectable, and identifier
converter types. Reproducible under any settings module, including the
isolated WP2.x harness settings (no DB or external services required —
URLconf import only).

Usage:
    DJANGO_SETTINGS_MODULE=tests.wp2_4.settings \
        WP2_4_MANIFEST=/path/to/manifest.json \
        .venv/bin/python tools/export_api_inventory.py > inventory.json
"""
import json
import os
import sys


def _walk_resolver(resolver, prefix=''):
    """Recursively yield (route, URLPattern) for every leaf pattern."""
    for pattern in resolver.url_patterns:
        route = prefix + str(pattern.pattern)
        if hasattr(pattern, 'url_patterns'):
            yield from _walk_resolver(pattern, route)
        else:
            yield route, pattern


_CONVERTER_RE = __import__('re').compile(r'<([A-Za-z_]\w*(?::[A-Za-z_]\w*)?)>')


def _converter_types(route):
    """Extract <converter:name> / <name> params from a route() string.

    re_path() routes (DefaultRouter output) contain regex groups like
    (?P<share_id>...) which are NOT path converters — those routes are
    flagged 'regex' and get an empty converter list.
    """
    if '(?P<' in route or route.startswith('^') or '$' in route:
        return [], True
    out = []
    for match in _CONVERTER_RE.finditer(route):
        inner = match.group(1)
        if ':' in inner:
            conv, name = inner.split(':', 1)
            out.append({'type': conv, 'param': name})
        else:
            out.append({'type': 'str', 'param': inner})
    return out, False


def _describe_callback(callback):
    """Introspect a view callback into a contract-relevant descriptor."""
    info = {
        'view': f'{getattr(callback, "__module__", "?")}.'
                f'{getattr(callback, "__name__", repr(callback))}',
    }
    cls = getattr(callback, 'cls', None)
    actions = getattr(callback, 'actions', None)
    if cls is not None and actions is not None:
        # DRF ViewSet.as_view({'get': 'list', ...}) or @api_view wrapper.
        info['kind'] = 'drf'
        info['viewset'] = getattr(cls, '__name__', repr(cls))
        info['module'] = getattr(cls, '__module__', '')
        info['actions'] = {m: a for m, a in sorted(actions.items())}
        info['methods'] = sorted(actions.keys())
        for attr, key in (
            ('permission_classes', 'permission_classes'),
            ('authentication_classes', 'authentication_classes'),
            ('throttle_classes', 'throttle_classes'),
        ):
            try:
                value = getattr(cls, attr, None)
                if value:
                    info[key] = [
                        getattr(c, '__name__', repr(c)) for c in value]
            except Exception:
                pass
    elif cls is not None:
        # APIView.as_view() without action map — methods come from the
        # handler attributes actually defined on the class.
        info['kind'] = 'drf'
        info['viewset'] = getattr(cls, '__name__', repr(cls))
        info['module'] = getattr(cls, '__module__', '')
        info['methods'] = sorted(
            m.upper() for m in getattr(cls, 'http_method_names', [])
            if m != 'options' and hasattr(cls, m))
        try:
            info['permission_classes'] = [
                getattr(c, '__name__', repr(c))
                for c in getattr(cls, 'permission_classes', []) or []]
            info['authentication_classes'] = [
                getattr(c, '__name__', repr(c))
                for c in getattr(cls, 'authentication_classes', []) or []]
        except Exception:
            pass
    else:
        info['kind'] = 'django'
        info['methods'] = None  # FBV method surface not statically reliable
    return info


def build_inventory():
    from django.urls import get_resolver
    resolver = get_resolver()
    entries = []
    for route, pattern in _walk_resolver(resolver):
        callback = pattern.callback
        entry = {
            'route': '/' + route.lstrip('/'),
            'name': pattern.name,
            'namespace': getattr(pattern, 'namespace', None),
            'app_name': getattr(pattern, 'app_name', None),
        }
        converters, is_regex = _converter_types(route)
        entry['converters'] = converters
        if is_regex:
            entry['regex'] = True
        entry.update(_describe_callback(callback))
        entries.append(entry)
    return entries


def main():
    import django
    django.setup()
    out = sys.argv[1] if len(sys.argv) > 1 else None
    entries = build_inventory()
    payload = {
        'settings_module': os.environ.get('DJANGO_SETTINGS_MODULE'),
        'total_routes': len(entries),
        'routes': entries,
    }
    text = json.dumps(payload, indent=2, sort_keys=False)
    if out:
        with open(out, 'w') as fh:
            fh.write(text + '\n')
        print(f'wrote {len(entries)} routes to {out}')
    else:
        print(text)


if __name__ == '__main__':
    main()
