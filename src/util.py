import json
import os
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
DEBUG_DIR = ROOT / "debug"


def load_config():
    with open(ROOT / "config.yaml", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    # A theme made of several shows (Anime): every show's words count as theme keywords.
    for theme in (cfg.get("themes") or {}).values():
        shows = theme.get("shows") or {}
        if shows:
            words = list(theme.get("keywords") or []) + [w for ws in shows.values() for w in (ws or [])]
            theme["keywords"] = list(dict.fromkeys(w.lower() for w in words))
    return cfg


def env(name, required=True, default=None):
    value = os.environ.get(name, "").strip()
    if not value:
        if required:
            raise RuntimeError(f"Missing setting {name}. Add it under the repo's Settings > Secrets and variables > Actions.")
        return default
    return value


def run_cap(cfg):
    """Most rows one search may add to the sheet (the owner's limit), or None when he asked for more this run."""
    if (env("RUN_OVER_LIMIT", required=False) or "").lower() in ("true", "1", "yes"):
        return None
    return int((cfg.get("limits") or {}).get("max_sheet_rows_per_run") or 0) or None


def capped(cfg, n):
    cap = run_cap(cfg)
    return min(n, cap) if cap else n


def find_key(obj, key):
    """Depth-first search for the first value stored under `key`."""
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            found = find_key(v, key)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for v in obj:
            found = find_key(v, key)
            if found is not None:
                return found
    return None


def as_list(x):
    if x is None:
        return []
    return x if isinstance(x, list) else [x]


def first(d, *keys):
    for k in keys:
        v = d.get(k)
        if v not in (None, "", [], {}):
            return v
    return None


def to_float(x, default=None):
    if x is None or x == "" or isinstance(x, bool):
        return default
    if isinstance(x, (int, float)):
        return float(x)
    if isinstance(x, dict):
        return to_float(first(x, "value", "amount", "minAmount", "min_amount"), default)
    m = re.search(r"-?\d+(?:\.\d+)?", str(x).replace(",", ""))
    return float(m.group()) if m else default


def rating_out_of_5(x):
    v = to_float(x)
    if v is None:
        return None
    return round(v / 20, 2) if v > 5 else v  # "96.4%" -> 4.82


def dump_debug(name, data):
    DEBUG_DIR.mkdir(exist_ok=True)
    with open(DEBUG_DIR / f"{name}.json", "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def sheet_text(value):
    """Keep Google Sheets from turning text into numbers or formulas."""
    s = "" if value is None else str(value)
    return "'" + s if s[:1] in ("=", "+", "-", "@") or s.isdigit() else s


def shape(obj, depth=0, max_depth=6):
    """Compact outline of a JSON reply (keys, types, short samples) for the job log."""
    pad = "  " * depth
    if depth > max_depth:
        return f"{pad}...\n"
    if isinstance(obj, dict):
        out = ""
        for k, v in obj.items():
            if isinstance(v, (dict, list)):
                out += f"{pad}{k}: {type(v).__name__}[{len(v)}]\n" + shape(v, depth + 1, max_depth)
            else:
                out += f"{pad}{k}: {str(v)[:70]!r}\n"
        return out
    if isinstance(obj, list):
        return shape(obj[0], depth, max_depth) if obj else ""
    return f"{pad}{str(obj)[:70]!r}\n"
