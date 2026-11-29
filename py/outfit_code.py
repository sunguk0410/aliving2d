"""
The capsule outfit code of a job's outfits (standard library only: the dashboard server reads it too).
"""
import json
import os
import re


def listing(job_dir):
    try:
        got = json.load(open(os.path.join(job_dir, 'outfits.json'), encoding='utf-8'))
    except (OSError, ValueError):
        return []
    return [o for o in got.get('list', []) if isinstance(o, dict) and re.fullmatch(r'o[0-9a-f]{4,12}', str(o.get('id', '')))]


# The capsule's outfit code (Backend_lab ADR 0041 · #265): an episode names its outfit by code (school_uniform …);
# the front looks for the model.json outfit whose label is that code and calls setOutfit(name). So an outfit with a
# code gets the code as its label (the Aliving2D name o1a2b3 changes when an outfit is made again, the code does not).
# outfits.json: list[].code, base.code = the picture's own clothes (model.json 'default')
CODE = re.compile(r'[a-z][a-z0-9_]{0,39}')


def base_code(job_dir):
    try:
        got = json.load(open(os.path.join(job_dir, 'outfits.json'), encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return ((got.get('base') or {}).get('code')) or None


def labels(job_dir):
    """{outfit id: model.json label} (the code if it has one, else its name) + 'default'."""
    out = {o['id']: o.get('code') or o.get('name') or o['id'] for o in listing(job_dir)}
    out['default'] = base_code(job_dir) or '기본'
    return out


def relabel(model_json, job_dir):
    """A built model's outfit labels set from outfits.json now (no rig needed: only the labels change)."""
    try:
        with open(model_json, encoding='utf-8') as f:
            m = json.load(f)
    except (OSError, ValueError):
        return False
    if not m.get('outfits'):
        return False
    lab = labels(job_dir)
    for o in m['outfits']:
        o['label'] = lab.get(o['name'], o['label'])
    with open(model_json, 'w', encoding='utf-8') as f:
        json.dump(m, f, separators=(',', ':'))           # as export_bundle writes it
    return True
