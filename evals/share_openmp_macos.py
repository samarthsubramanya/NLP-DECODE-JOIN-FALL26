"""Repair duplicate OpenMP runtimes in the active macOS Python environment.

FAISS, scikit-learn and PyTorch wheels can each bundle libomp.dylib. Link the
FAISS/sklearn copies to PyTorch's runtime (same declared compatibility version),
retaining each original alongside the link. No duplicate-runtime suppression is
enabled. Reinstalling those packages may require running this repair again.
"""
import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path


def compatibility(path):
    output = subprocess.check_output(['otool', '-L', str(path)], text=True)
    match = re.search(r'libomp\.dylib \(compatibility version ([\d.]+),', output)
    if not match:
        raise RuntimeError(f'Cannot identify OpenMP compatibility version: {path}')
    return match[1]


def main():
    if sys.platform != 'darwin':
        raise SystemExit('This repair is only for macOS')
    locations = {}
    for name in ('torch', 'faiss', 'sklearn'):
        spec = importlib.util.find_spec(name)
        if spec is None:
            raise RuntimeError(f'{name} is not installed in {sys.executable}')
        locations[name] = Path(spec.origin).parent
    shared = locations['torch'] / 'lib/libomp.dylib'
    version = compatibility(shared)
    for name in ('faiss', 'sklearn'):
        runtime = locations[name] / '.dylibs/libomp.dylib'
        if runtime.resolve() == shared.resolve():
            print(f'{name}: already shares PyTorch OpenMP')
            continue
        if compatibility(runtime) != version:
            raise RuntimeError(f'OpenMP ABI mismatch for {name}; no files changed for this package')
        backup = runtime.with_name('libomp.dylib.before-shared-runtime')
        if backup.exists():
            raise FileExistsError(f'Existing backup: {backup}')
        runtime.rename(backup)
        try:
            runtime.symlink_to(os.path.relpath(shared, runtime.parent))
        except Exception:
            backup.rename(runtime)
            raise
        print(f'{name}: linked to {shared}; original retained at {backup}')


if __name__ == '__main__':
    main()
