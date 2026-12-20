#!/usr/bin/env python3
"""Publish closed files from a trusted local staging directory to a NAS."""
import argparse
import ctypes
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import tempfile
import time
import uuid


def log(event, **fields):
    line = json.dumps(dict(time=time.time(), event=event, **fields), ensure_ascii=False)
    print(line, flush=True)
    if event == 'error' and os.getenv('STORAGE_NOTIFY'):
        try:
            subprocess.run(shlex.split(os.environ['STORAGE_NOTIFY']), input=line+'\n',
                           text=True, check=True, timeout=30, stdout=subprocess.DEVNULL)
        except Exception:
            log('notification_failed')


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def publish(tmp, dst):
    # Atomic no-clobber. NFSv3 lacks RENAME_NOREPLACE.
    libc = ctypes.CDLL(None, use_errno=True)
    if hasattr(libc, 'renameat2'):
        if libc.renameat2(-100, os.fsencode(tmp), -100, os.fsencode(dst), 1) == 0:
            return 'renameat2'
        err = ctypes.get_errno()
        if err not in (errno.ENOSYS, errno.EINVAL, errno.EOPNOTSUPP):
            raise OSError(err, os.strerror(err))
    os.link(tmp, dst)
    tmp.unlink()
    return 'link+unlink'


def version(path):
    s = path.lstat()
    if not stat.S_ISREG(s.st_mode) or not s.st_size:
        raise ValueError('expected nonempty regular file')
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def transfer(src, dest, args):
    initial = version(src)
    dst = dest / src.name
    if os.path.lexists(dst):
        raise FileExistsError(str(dst))
    # Only known encoded formats can be removed without the TS override.
    protected = src.suffix.lower() not in {'.mp4', '.mkv', '.webm', '.m4v'}
    remove = not protected or args.delete_ts
    if args.leave_symlink and not remove:
        raise ValueError('copy-only source cannot be replaced by symlink')
    if args.dry_run:
        log('plan', src=str(src), dst=str(dst), remove=remove)
        return
    if args.verify:
        result = subprocess.run([*shlex.split(args.verify), str(src)],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                timeout=7200)
        if result.returncode:
            raise ValueError(f'verify failed rc={result.returncode}')
        log('verified', src=str(src), rc=0)
    with src.open('rb') as f, tempfile.NamedTemporaryFile(
            dir=dest, suffix='.partial', delete=False) as out:
        tmp = Path(out.name)
        try:
            shutil.copyfileobj(f, out, 1024*1024)
            out.flush()
            os.fsync(out.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        sha = digest(src)
        if digest(tmp) != sha or version(src) != initial:
            raise ValueError('checksum mismatch or changed source')
        method = publish(tmp, dst)
    finally:
        tmp.unlink(missing_ok=True)
    directory = os.open(dest, os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    if digest(dst) != sha or version(src) != initial:
        raise ValueError('published checksum mismatch or changed source')
    action = 'copy'
    if remove:
        if args.leave_symlink:
            link = src.with_name('.link-' + uuid.uuid4().hex)
            link.symlink_to(dst)
            try:
                if version(src) != initial:
                    raise ValueError('changed source')
                os.replace(link, src)
            finally:
                link.unlink(missing_ok=True)
            action = 'symlink'
        else:
            src.unlink()
            action = 'move'
    log(action, src=str(src), dst=str(dst), bytes=initial[2], sha256=sha, method=method)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('source', type=Path)
    p.add_argument('destination', type=Path)
    p.add_argument('--verify', help='command prefix, source path appended')
    for flag in ('retry', 'leave-symlink', 'dry-run', 'delete-ts'):
        p.add_argument('--'+flag, action='store_true')
    args = p.parse_args()
    failed = False
    try:
        with open('/run/lock/epgstation-storage.lock', 'a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if args.delete_ts and (not args.verify or args.retry or
                                   args.source.suffix.lower() not in {'.ts', '.m2ts', '.mts'}):
                raise ValueError('delete-ts requires a single TS and verify')
            dest = args.destination.resolve(strict=True)
            root = Path('/mnt/nas/Record')
            if not (dest.is_dir() and dest.is_relative_to(root) and
                    os.path.ismount(root) and dest.stat().st_dev == root.stat().st_dev and
                    any(row.split()[4] == str(root) and row.split(' - ')[1].split()[0]
                        in ('nfs', 'nfs4', 'cifs') for row in
                        Path('/proc/self/mountinfo').read_text().splitlines())):
                raise ValueError('expected mounted NAS directory')
            source = args.source.absolute()
            if source.lstat().st_dev == dest.stat().st_dev:
                raise ValueError('source must be local')
            files = [source]
            if args.retry:
                if source.is_symlink():
                    raise ValueError('symlink queue')
                files = sorted(x for x in source.iterdir() if not x.is_symlink()
                               and x.is_file() and not x.name.startswith('.')
                               and x.suffix.lower() in {'.mp4', '.mkv', '.webm', '.m4v'})
            for src in files:
                try:
                    transfer(src, dest, args)
                except Exception as e:
                    failed = True
                    log('error', src=str(src), reason=str(e))
    except Exception as e:
        log('error', src=str(args.source), reason=str(e))
        return 1
    return int(failed)


if __name__ == '__main__':
    raise SystemExit(main())
