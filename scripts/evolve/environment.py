"""Record actual local knowledge content without loading answers into Agent prompts."""
import hashlib
import json
import subprocess


def capture(root):
    root = root.resolve()
    def git(*args):
        result = subprocess.run(['git', '-C', str(root), *args], capture_output=True,
                                text=True, encoding='utf-8', errors='replace')
        return result.stdout.strip() if result.returncode == 0 else None
    files = {}
    for path in sorted((root / 'knowledge').rglob('*')):
        if path.is_symlink() or not path.is_file():
            continue
        # Resolve before opening to avoid following a directory link outside the repository.
        if not path.resolve().is_relative_to(root):
            continue
        files[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    digest = hashlib.sha256(json.dumps(files, sort_keys=True, ensure_ascii=False,
                                      separators=(',', ':')).encode()).hexdigest()
    status = git('status', '--porcelain', '--', 'knowledge')
    changes = git('diff', 'HEAD', '--binary')
    code_status = git('status', '--porcelain', '--untracked-files=no')
    return {'commit': git('rev-parse', 'HEAD'), 'branch': git('branch', '--show-current'),
            'codeChanges': code_status.splitlines() if code_status else [],
            'codeSummary': hashlib.sha256(changes.encode()).hexdigest() if changes is not None else None,
            'knowledge': {'summary': digest, 'files': files, 'fileCount': len(files),
                          'localChanges': status.splitlines() if status else [],
                          'statusKnown': status is not None}}
