"""TypeSafe's Jev model: quick yes/no and pick-one answers about a story, with probabilities.

Jev (https://docs.typesafe.ai) only answers typed questions about the text we send. It never writes anything, so it
judges (good news? really Mansfield, Ohio? an obituary? which section?) while captions and write-ups stay as they are.
About $0.04 per million words in, so a whole day of feeds costs well under a cent.

Every caller keeps its word lists as the backup: when the TYPESAFE_API_KEY secret is missing, Jev is down or slow, or
an answer doesn't come back, ask() returns None for that item and the old rules decide, exactly as before Jev.

Answers are cached in .jev-cache.json (kept between GitHub runs by actions/cache), so a story is only asked about once,
not every 15 minutes. Change VERSION when the questions change, so old answers are asked again.
"""
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

API = "https://api.typesafe.ai/v1/systemone"
MODEL = os.environ.get("JEV_MODEL", "jev-latest")
CACHE = Path(os.environ.get("JEV_CACHE", Path(__file__).resolve().parent / ".jev-cache.json"))
CACHE_DAYS = 45
PARALLEL = 8
BUDGET_SECONDS = 90  # the whole build waits at most this long for Jev; anything not answered by then uses the word lists

_cache = None
_stats = {"asked": 0, "cached": 0, "failed": 0, "tokens": 0}


def available():
    return bool(os.environ.get("TYPESAFE_API_KEY"))


def _load():
    global _cache
    if _cache is None:
        try:
            _cache = json.loads(CACHE.read_text())
        except (OSError, ValueError):
            _cache = {}
        cutoff = time.time() - CACHE_DAYS * 86400
        _cache = {k: v for k, v in _cache.items() if v.get("t", 0) > cutoff}
    return _cache


def save():
    if _cache is not None:
        try:
            CACHE.write_text(json.dumps(_cache, separators=(",", ":")))
        except OSError as exc:
            print(f"  jev: couldn't save the cache ({exc})", file=sys.stderr)


def stats():
    return dict(_stats)


def call(state, questions, timeout=15, images=None):
    """One Jev request. Returns {question name: answer} or raises. images: {placeholder: (format, base64)}."""
    body = {"model": MODEL, "state": state, "questions": questions}
    headers = {"Authorization": f"Bearer {os.environ['TYPESAFE_API_KEY']}", "Content-Type": "application/json"}
    if images:
        body["assets"] = {k: {"type": "image", "format": f, "data_base64": b} for k, (f, b) in images.items()}
        headers["TypeSafe-Danger-Zone-Images"] = "true"
    req = urllib.request.Request(API, data=json.dumps(body).encode(), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        out = json.loads(resp.read())
    _stats["tokens"] += (out.get("usage") or {}).get("input_tokens") or 0
    return out["answers"]


def flatten(answers):
    """Jev's answers as plain numbers: noul -> probability of yes; choice -> {choice, confidence, probabilities}."""
    flat = {}
    for name, a in answers.items():
        if a.get("type") == "noul":
            flat[name] = a.get("noul")
        elif a.get("type") == "choice":
            flat[name] = {"choice": a.get("choice"), "confidence": a.get("confidence"), "p": a.get("probabilities") or {}}
        elif a.get("type") == "score":
            flat[name] = {"score": a.get("score"), "confidence": a.get("confidence")}
    return flat


def ask_many(items, state_of, questions, version):
    """Ask the same questions about many items, in parallel, with the cache. Returns a list (same order as items) of
    flattened answers, or None for any item Jev didn't answer (the caller falls back to its rules)."""
    if not items:
        return []
    if not available():
        return [None] * len(items)
    cache = _load()
    keys = []
    for it in items:
        state = state_of(it)
        keys.append(hashlib.sha1(json.dumps([version, MODEL, state], sort_keys=True).encode()).hexdigest()[:20])
    todo = [(i, k) for i, k in enumerate(keys) if k not in cache]
    _stats["cached"] += len(items) - len(todo)
    deadline = time.time() + BUDGET_SECONDS
    failures = [0]

    def one(job):
        i, k = job
        if time.time() > deadline or failures[0] >= 5:  # out of time, or Jev is clearly down: stop asking
            return
        try:
            cache[k] = {"t": time.time(), "a": flatten(call(state_of(items[i]), questions))}
            _stats["asked"] += 1
        except (urllib.error.URLError, OSError, ValueError, KeyError) as exc:
            failures[0] += 1
            _stats["failed"] += 1
            if failures[0] == 1:
                print(f"  jev: {str(exc)[:160]}", file=sys.stderr)

    with ThreadPoolExecutor(PARALLEL) as pool:
        list(pool.map(one, todo))
    return [cache[k]["a"] if k in cache else None for k in keys]
