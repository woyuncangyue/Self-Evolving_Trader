"""Active cards only: one JSON object per file, grouped by symbol."""
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import tempfile
from copy import deepcopy
from functools import lru_cache

log = logging.getLogger(__name__)


def folder(symbol):
    name = symbol or '_unknown'
    if (not re.fullmatch(r'[\w.+@#-]{1,80}', name) or name.endswith('.')
            or name.lower().split('.')[0] in {'compressed_out', 'con', 'prn', 'aux', 'nul',
                                             *(f'{p}{i}' for p in ('com', 'lpt') for i in range(10))}):
        return '_symbol_' + hashlib.sha256(name.encode()).hexdigest()[:16]
    return name


def files(base):
    if not base.exists():
        return
    with os.scandir(base) as dirs:
        for d in dirs:
            if not d.is_dir(follow_symlinks=False) or d.name == 'compressed_out' or Path(d.path).resolve().parent != base.resolve():
                continue
            with os.scandir(d.path) as entries:
                for e in entries:
                    if e.name.lower().endswith('.json') and e.is_file(follow_symlinks=False):
                        try:
                            st = e.stat(follow_symlinks=False)
                        except FileNotFoundError:
                            continue
                        yield e.path, st.st_mtime_ns, st.st_size


@lru_cache(maxsize=8192)
def _parse(path, mtime, size):
    try:
        with open(path, encoding='utf-8-sig') as f:
            return json.load(f)
    except (ValueError, RecursionError):
        log.warning('跳过无法解析的经验卡: %s', path)
        return None


def put(base, card, key, path=None, prefix=''):
    directory = base / folder(card.get('symbol'))
    directory.mkdir(parents=True, exist_ok=True)
    if directory.resolve().parent != base.resolve() or directory.is_symlink():
        raise ValueError('invalid card directory')
    if path is None:
        digest = hashlib.sha256(json.dumps([card['cycle'], card[key]], ensure_ascii=False).encode()).hexdigest()[:32]
        path = directory / (prefix + digest + '.json')
        if path.exists() or path.is_symlink():
            if json.loads(path.read_text('utf-8-sig')) == card:
                return path
            raise ValueError(f'card filename conflict: {path}')
    with tempfile.NamedTemporaryFile(dir=directory, delete=False, mode='w', encoding='utf8') as f:
        tmp = Path(f.name)
        try:
            json.dump(card, f, ensure_ascii=False, allow_nan=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        replacing = path.exists()
        os.replace(tmp, path)
        if replacing:
            # Windows may reuse both size and timestamp for a feedback update.
            _parse.cache_clear()
    finally:
        tmp.unlink(missing_ok=True)
    return path


def migrate(legacy, key):
    if not legacy.is_file():
        return
    original = legacy.read_bytes()
    rows = [json.loads(line) for line in original.decode('utf-8-sig').splitlines() if line.strip()]
    for i, row in enumerate(rows):
        if row['cycle'] != legacy.stem:
            raise ValueError('legacy cycle mismatch')
        path = put(legacy.parent, row, key, prefix=f'{i:08d}_')
        if json.loads(path.read_text('utf8')) != row:
            raise ValueError('card migration verification failed')
    backup = legacy.with_suffix('.jsonl.bak')
    if backup.exists() or legacy.read_bytes() != original:
        raise RuntimeError('legacy library changed or backup already exists')
    legacy.rename(backup)


def records(legacy, key, valid):
    migrate(legacy, key)
    found = {}
    for sig in sorted(files(legacy.parent), key=lambda s: (os.path.basename(s[0]), s[0])):
        try:
            row = _parse(*sig)
        except FileNotFoundError:
            continue
        if not isinstance(row, dict) or row.get('cycle') != legacy.stem:
            continue
        path = Path(sig[0])
        try:
            ok = valid(row, legacy.stem) and folder(row.get('symbol')) == path.parent.name
        except (TypeError, ValueError, OverflowError):
            ok = False
        if not ok:
            log.warning('跳过格式或品种不匹配的经验卡: %s', path)
            continue
        found.setdefault(row[key], []).append((path, row))
    return found


def load(legacy, key, valid):
    return [deepcopy(group[0][1]) for group in records(legacy, key, valid).values()]


def update(legacy, key, valid, rows, archived):
    current = records(legacy, key, valid)
    for row in rows:
        group = current.get(row[key])
        if not group:
            put(legacy.parent, row, key)
        elif row != group[0][1]:
            put(legacy.parent, row, key, group[0][0])
    # Only retire IDs explicitly written to the archive, never unrelated imports.
    for ident in archived:
        for path, row in current.get(ident, []):
            if row == current[ident][0][1] and json.loads(path.read_text('utf-8-sig')) == row:
                path.unlink()
