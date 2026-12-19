"""Read-only Windows FAT32 name preflight for a staging tree. Python 3.12+."""
import argparse
import re
import sys
from pathlib import Path

SFN = re.compile(r"[A-Za-z0-9!#$%&'()@^_`{}-]{1,8}(?:[.][A-Za-z0-9!#$%&'()@^_`{}-]{1,3})?")
DEVICE = re.compile(r"CON|NUL|PRN|AUX|COM[1-9]|LPT[1-9]", re.I)


def risks(name, directory=False):
    flags = []
    low = name.lower()
    if DEVICE.fullmatch(name.split('.')[0].rstrip()):
        flags.append('WIN_RESERVED')
    if '~' in name:
        flags.append('TILDE')
    elif not SFN.fullmatch(name):
        flags.append('SFN_RISK')
    if not directory and low.endswith(('.wlm', '.wlm.disabled')):
        stem = low.removesuffix('.disabled')[:-4]
        if not name.isascii() or not re.fullmatch('[a-z0-9_-]{1,27}', stem):
            flags.append('C201_INVALID')
    return flags


def scan(root):
    pending = [root]
    total = bad = 0
    while pending:
        directory = pending.pop()
        seen = set()
        for p in sorted(directory.iterdir()):
            if p.is_symlink() or p.is_junction():
                raise ValueError(f'link or junction not scanned: {p}')
            folder = p.is_dir()
            if folder:
                pending.append(p)
            low = p.name.lower()
            kind = ('DIR' if folder else 'WLM' if low.endswith(('.wlm', '.wlm.disabled'))
                    else 'HOST' if low.endswith('.manifest.json') else 'FILE')
            flags = risks(p.name, folder)
            key = low.rstrip(' .')
            if key in seen:
                flags.append('WIN_COLLISION')
            seen.add(key)
            total += 1
            if flags:
                bad += 1
                print(kind, ','.join(flags), p.relative_to(root).as_posix(), sep='\t')
    print(f'{root}  entries={total}  flagged={bad}')
    if not total:
        raise ValueError('empty staging tree')
    return bool(bad)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('trees', nargs='+', type=Path, help='local directories whose contents will be copied')
    status = 0
    for tree in parser.parse_args().trees:
        try:
            if tree.is_symlink() or tree.is_junction():
                raise ValueError('linked staging root')
            status = max(status, int(scan(tree)))
        except (ValueError, OSError) as exc:
            print(f'ERROR {tree}: {exc}', file=sys.stderr)
            status = 2
    return status


if __name__ == '__main__':
    sys.exit(main())
