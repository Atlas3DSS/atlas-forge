"""Loads atlas_ui_schema.json, applies user and project override files, resolves {token.references} and checks contrast.

    python3 tools/atlas_tokens.py [--user FILE] [--project FILE] [--surface NAME] [--out resolved.json]

Override rules (see "customization" in the schema): deep merge by key; an unknown key, a wrong type or an
unresolvable reference is reported and the shipped default is kept for that key. A bad override file never raises.
Importable: resolve(user=None, project=None, surface=None) -> (tokens, problems). With a surface (omni, blender,
godot, dragonfruit), keybinds.mode_toggle is that surface's key and every reference to it follows.
"""
import argparse, copy, json, os, re, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCHEMA = os.path.join(ROOT, 'atlas_ui_schema.json')
REF = re.compile(r'\{([a-z0-9_.]+)\}')
HEX = re.compile(r'^#[0-9A-Fa-f]{6}$')


def _get(d, path):
    for k in path.split('.'):
        if not isinstance(d, dict) or k not in d: raise KeyError(path)
        d = d[k]
    return d


def _merge(base, over, path, problems):
    """Deep-merge `over` into `base` in place, keeping the default wherever the override is unusable."""
    if not isinstance(over, dict):
        problems.append(f'{path or "<root>"}: override file must hold an object; ignored'); return
    for k, v in over.items():
        p = f'{path}.{k}' if path else k
        if k not in base:
            problems.append(f'{p}: unknown key, ignored'); continue
        if isinstance(base[k], dict):
            if isinstance(v, dict): _merge(base[k], v, p, problems)
            else: problems.append(f'{p}: expected an object, default kept')
        elif isinstance(v, dict) or (isinstance(base[k], str) and not isinstance(v, str)) or isinstance(v, bool) != isinstance(base[k], bool) or (isinstance(base[k], (int, float)) and not isinstance(base[k], bool) and not isinstance(v, (int, float, str))) or (isinstance(base[k], list) != isinstance(v, list)):
            problems.append(f'{p}: wrong type, default kept')
        elif isinstance(base[k], str) and HEX.match(base[k]) and not (isinstance(v, str) and (HEX.match(v) or REF.fullmatch(v))):
            problems.append(f'{p}: not a #RRGGBB colour or a token reference, default kept')
        else:
            base[k] = v


class _Unresolved:
    pass


def _resolve_refs(tree, keep_raw=False):
    """Replace every {reference}. One that cannot be followed becomes _Unresolved for _repair to handle, or stays as
    written when keep_raw is set (used for the shipped defaults, so a mistake in the schema cannot break loading)."""
    def value(v, depth=0):
        if isinstance(v, str):
            m = REF.fullmatch(v)
            if m:  # a whole-value reference keeps the referenced type (number, colour, list)
                try: return value(_get(tree, m.group(1)), depth + 1) if depth < 16 else (v if keep_raw else _Unresolved)
                except KeyError: return v if keep_raw else _Unresolved
            parts = [value('{' + mm.group(1) + '}', depth + 1) for mm in REF.finditer(v)]
            return (v if keep_raw else _Unresolved) if _Unresolved in parts else REF.sub(lambda mm: str(parts.pop(0)), v)
        if isinstance(v, dict): return {k: value(x, depth) for k, x in v.items()}
        if isinstance(v, list): return [value(x, depth) for x in v]
        return v
    return value(tree)


def _repair(got, good, path, problems):
    """Keep the shipped value wherever the resolved override is unresolved or no longer the same kind of value."""
    if isinstance(good, dict):
        return {k: _repair(got.get(k, _Unresolved) if isinstance(got, dict) else _Unresolved, v, f'{path}.{k}' if path else k, problems) for k, v in good.items()}
    num = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool)
    if got is _Unresolved: problems.append(f'{path}: unresolvable reference, default kept'); return good
    if isinstance(good, str) and HEX.match(good) and not (isinstance(got, str) and HEX.match(got)): problems.append(f'{path}: not a #RRGGBB colour, default kept'); return good
    if num(good) and not num(got): problems.append(f'{path}: not a number, default kept'); return good
    if isinstance(good, list) and (not isinstance(got, list) or _Unresolved in got): problems.append(f'{path}: not a usable list, default kept'); return good
    return got


def _apply_surface(tree, surface, fallback=None, problems=None):
    """Make keybinds.mode_toggle the key this surface uses, before references are resolved, so that every
    {keybinds.mode_toggle} follows it. An unusable entry falls back to the shipped one."""
    kb = tree['keybinds']; by = _resolve_refs(tree, keep_raw=True)['keybinds']['mode_toggle_by_surface']
    usable = lambda v: isinstance(v, str) and v and not REF.search(v)
    if problems is not None: problems += [f'keybinds.mode_toggle_by_surface.{k}: not a usable key, default kept' for k, v in by.items() if not usable(v)]
    by = {k: v if usable(v) else (fallback or {}).get(k, kb['mode_toggle']) for k, v in by.items()}
    kb['mode_toggle_by_surface'] = by; kb['mode_toggle'] = by[surface]
    return by


def luminance(hex_):
    ch = [int(hex_[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in ch]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a, b):
    la, lb = sorted((luminance(a), luminance(b)), reverse=True); return (la + 0.05) / (lb + 0.05)


def resolve(user=None, project=None, surface=None):
    defaults = json.load(open(SCHEMA)); tree = copy.deepcopy(defaults); problems = []
    for label, path in (('user', user), ('project', project)):
        if not path: continue
        try: over = json.load(open(path))
        except (OSError, ValueError) as e:
            problems.append(f'{label} file {os.path.basename(path)}: unreadable ({type(e).__name__}), shipped defaults used'); continue
        _merge(tree, over, '', problems)
    if surface is not None:
        if surface in defaults['keybinds']['mode_toggle_by_surface']: _apply_surface(tree, surface, _apply_surface(defaults, surface), problems)
        else: problems.append(f'surface {surface}: unknown, shared keybinds used')
    tokens = _repair(_resolve_refs(tree), _resolve_refs(defaults, keep_raw=True), '', problems)
    acc = tokens['accessibility']
    for key, floor in (('checked_pairs', acc['min_contrast_text']), ('checked_ui_pairs', acc['min_contrast_ui'])):
        for fg, bg in acc[key]:
            c = contrast(_get(tokens, fg), _get(tokens, bg))
            if c < floor: problems.append(f'contrast {fg} on {bg} is {c:.2f}, below {floor}')
    return tokens, problems


if __name__ == '__main__':
    ap = argparse.ArgumentParser(); ap.add_argument('--user'); ap.add_argument('--project'); ap.add_argument('--surface'); ap.add_argument('--out')
    a = ap.parse_args(); tokens, problems = resolve(a.user, a.project, a.surface)
    for p in problems: print('NOTE:', p, file=sys.stderr)
    if a.out: json.dump(tokens, open(a.out, 'w'), indent=1)
    else: print(json.dumps(tokens['color'], indent=1))
