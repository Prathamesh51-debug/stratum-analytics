"""Protected local backup and clean staging restore. Run CLI with the service stopped."""
import argparse
from contextlib import ExitStack, closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import stat
import tempfile
from uuid import uuid4, UUID
import zipfile

from fastapi import HTTPException

MAX_ARCHIVE_BYTES = 2 * 1024**3
MAX_FILES = 10000
MAX_MANIFEST_BYTES = 4 * 1024**2
EXCLUDED = {'.system/backups', '.system/recovery'}


def _excluded(relative):
    relative = relative.casefold()
    return any(relative == item or relative.startswith(item + '/') for item in EXCLUDED)


def _hash(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024**2), b''):
            digest.update(chunk)
    return digest.hexdigest()


def backup_dir(root):
    root = Path(root).resolve()
    path = root / '.system' / 'backups'
    if not path.resolve().is_relative_to(root):
        raise HTTPException(422, 'The protected backup directory must be inside the data store.')
    path.mkdir(parents=True, exist_ok=True)
    return path


def backup_path(root, identifier):
    try:
        if str(UUID(identifier)) != identifier:
            raise ValueError
    except (ValueError, TypeError):
        raise HTTPException(404, 'Backup not found.') from None
    path = backup_dir(root) / (identifier + '.zip')
    if not path.is_file() or path.is_symlink():
        raise HTTPException(404, 'Backup not found.')
    return path


def create_backup(root, store=None):
    root = Path(root).resolve()
    folder = backup_dir(root)
    identifier = str(uuid4())
    destination = folder / (identifier + '.zip')
    pending = folder / (identifier + '.tmp')
    files = []
    with ExitStack() as locks:
        from services.platform import storage_reservation
        source_bytes = sqlite_bytes = count = 0
        for candidate in root.rglob('*'):
            relative = candidate.relative_to(root).as_posix()
            if _excluded(relative):
                continue
            if candidate.is_symlink() or not candidate.resolve().is_relative_to(root):
                raise HTTPException(422, 'Backups refuse links outside the data store.')
            if candidate.is_file() and not candidate.name.endswith(('-wal', '-shm', '-journal', '.tmp')):
                size = candidate.stat().st_size
                wal = candidate.with_name(candidate.name + '-wal')
                if candidate.suffix == '.sqlite3' and wal.is_file():
                    # Uncheckpointed WAL pages can make the consistent backup larger than the main file.
                    size += wal.stat().st_size
                source_bytes += size
                sqlite_bytes += size if candidate.suffix == '.sqlite3' else 0
                count += 1
        if source_bytes > MAX_ARCHIVE_BYTES or count >= MAX_FILES:
            raise HTTPException(413, 'Backup exceeds the 2 GB or 10,000 file limit.')
        # Stored ZIP bytes, consistent SQLite scratch copies, manifest and ZIP directory overhead all count.
        locks.enter_context(storage_reservation(root, source_bytes + sqlite_bytes + 4096 + count * 768))
        if store is not None:
            for path in sorted(root.rglob('metadata.json')):
                try:
                    UUID(path.parent.name)
                except ValueError:
                    continue
                locks.enter_context(store.lock(path.parent.name))
        try:
            with tempfile.TemporaryDirectory(dir=folder) as scratch, zipfile.ZipFile(pending, 'w', compression=zipfile.ZIP_STORED) as archive:
                total = 0
                for path in sorted(root.rglob('*')):
                    relative = path.relative_to(root).as_posix()
                    if _excluded(relative):
                        continue
                    if path.is_symlink() or not path.resolve().is_relative_to(root):
                        raise HTTPException(422, 'Backups refuse symbolic links in the data store.')
                    if not path.is_file() or path.name.endswith(('-wal', '-shm', '-journal', '.tmp')):
                        continue
                    source = path
                    if path.suffix == '.sqlite3':
                        source = Path(scratch) / (str(uuid4()) + '.sqlite3')
                        with closing(sqlite3.connect(path)) as db, closing(sqlite3.connect(source)) as target:
                            db.backup(target)
                    size = source.stat().st_size
                    total += size
                    if total > MAX_ARCHIVE_BYTES or len(files) >= MAX_FILES - 1:
                        raise HTTPException(413, 'Backup exceeds the 2 GB or 10,000 file limit.')
                    files.append({'path': relative, 'size': size, 'sha256': _hash(source)})
                    archive.write(source, relative)
                manifest = {'format': 1, 'created_at': datetime.now(timezone.utc).isoformat(), 'files': files}
                archive.writestr('backup-manifest.json', json.dumps(manifest, sort_keys=True))
            if pending.stat().st_size > MAX_ARCHIVE_BYTES:
                raise HTTPException(413, 'Backup archive exceeds the 2 GB limit.')
            # Never publish a backup which this same verifier cannot restore.
            verify_archive(pending)
            os.replace(pending, destination)
            result = {'id': identifier, 'created_at': manifest['created_at'], 'size': destination.stat().st_size,
                      'sha256': _hash(destination), 'files': len(files), 'format': 1}
            (folder / (identifier + '.json')).write_text(json.dumps(result), encoding='utf-8')
            return result
        finally:
            pending.unlink(missing_ok=True)


def list_backups(root):
    rows = []
    for path in backup_dir(root).glob('*.json'):
        try:
            row = json.loads(path.read_text(encoding='utf-8'))
            backup_path(root, row['id'])
            rows.append(row)
        except (ValueError, KeyError, HTTPException):
            continue
    return sorted(rows, key=lambda row: row['created_at'], reverse=True)


def verify_archive(path, expected_sha256=None):
    path = Path(path)
    if path.stat().st_size > MAX_ARCHIVE_BYTES:
        raise HTTPException(413, 'Backup exceeds the archive size limit.')
    digest = _hash(path)
    if expected_sha256 and digest != expected_sha256:
        raise HTTPException(422, 'Backup archive checksum does not match the protected catalog.')
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_FILES or sum(info.file_size for info in entries) > MAX_ARCHIVE_BYTES:
                raise HTTPException(413, 'Backup exceeds extraction limits.')
            names = set()
            for info in entries:
                name = info.filename
                parts = PurePosixPath(name).parts
                if (not parts or name.startswith('/') or '\\' in name or ':' in name or any(p in {'.', '..'} for p in parts)
                        or name != PurePosixPath(name).as_posix() or name.casefold() in names or info.is_dir()
                        or any(p.endswith((' ', '.')) or p.split('.')[0].upper() in {'CON','PRN','AUX','NUL',*[f'COM{i}' for i in range(1,10)],*[f'LPT{i}' for i in range(1,10)]} for p in parts)
                        or stat.S_ISLNK(info.external_attr >> 16) or info.flag_bits & 1
                        or info.file_size > max(info.compress_size, 1) * 200):
                    raise HTTPException(422, 'Backup contains unsafe or duplicate entries.')
                names.add(name.casefold())
            manifest_info = archive.getinfo('backup-manifest.json')
            if manifest_info.file_size > MAX_MANIFEST_BYTES:
                raise HTTPException(413, 'Backup manifest exceeds the limit.')
            manifest = json.loads(archive.read(manifest_info))
            if manifest.get('format') != 1 or not isinstance(manifest.get('files'), list):
                raise HTTPException(422, 'Unsupported backup manifest.')
            listed = {item['path'].casefold() for item in manifest['files']}
            if len(listed) != len(manifest['files']) or names != listed | {'backup-manifest.json'}:
                raise HTTPException(422, 'Backup manifest does not match archive contents.')
            for item in manifest['files']:
                info = archive.getinfo(item['path'])
                if info.file_size != item['size']:
                    raise HTTPException(422, 'Backup file size does not match its manifest.')
                value = hashlib.sha256()
                with archive.open(info) as stream:
                    for chunk in iter(lambda: stream.read(1024**2), b''):
                        value.update(chunk)
                if value.hexdigest() != item['sha256']:
                    raise HTTPException(422, 'Backup file checksum does not match its manifest.')
    except (zipfile.BadZipFile, KeyError, ValueError, TypeError, RuntimeError) as exc:
        raise HTTPException(422, 'Backup is corrupt or its manifest is invalid.') from exc
    return {'verified': True, 'sha256': digest, 'files': len(manifest['files']), 'manifest': manifest}


def verify_backup(root, identifier):
    path = backup_path(root, identifier)
    try:
        metadata = json.loads(path.with_suffix('.json').read_text(encoding='utf-8'))
        checksum = metadata['sha256']
        if not isinstance(checksum, str) or not re.fullmatch(r'[0-9a-f]{64}', checksum):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError):
        raise HTTPException(422, 'The protected backup catalog is unavailable.') from None
    result = verify_archive(path, checksum)
    return {key: value for key, value in result.items() if key != 'manifest'}


def restore_archive(archive_path, staging, *, live_root=None, expected_sha256=None):
    staging = Path(staging).resolve()
    if live_root is not None:
        live = Path(live_root).resolve()
        recovery = live / '.system' / 'recovery'
        if staging == live or (staging.is_relative_to(live) and not staging.is_relative_to(recovery)) or live.is_relative_to(staging):
            raise HTTPException(409, 'Restore requires a separate empty staging store; the live store cannot be overwritten.')
    if staging.exists() and (not staging.is_dir() or any(staging.iterdir())):
        raise HTTPException(409, 'Restore destination must be empty.')
    verified = verify_archive(archive_path, expected_sha256)
    from services import platform
    manifest = verified['manifest']['files']
    extracted_bytes = sum(item['size'] for item in manifest)
    sqlite_bytes = sum(item['size'] for item in manifest if Path(item['path']).suffix == '.sqlite3')
    # Session revocation can create rollback journals; include conservative SQLite and directory headroom.
    expected_growth = extracted_bytes + sqlite_bytes * 2 + 64 * 1024 + len(manifest) * 512
    with ExitStack() as capacity:
        if live_root is not None and staging.is_relative_to(Path(live_root).resolve()):
            # API staging shares the deployment quota and concurrent-writer reservations.
            capacity.enter_context(platform.storage_reservation(live_root, expected_growth))
        else:
            # A stopped-service CLI restore to another store must check that target volume,
            # without charging its copy against the unrelated live store's quota.
            ancestor = staging.parent
            while not ancestor.exists():
                ancestor = ancestor.parent
            if shutil.disk_usage(ancestor).free - expected_growth < platform.MIN_FREE_BYTES:
                raise HTTPException(507, 'The staging volume has insufficient free space for a clean restore.')
        staging.parent.mkdir(parents=True, exist_ok=True)
        scratch = Path(tempfile.mkdtemp(prefix='restore-', dir=staging.parent))
        try:
            with zipfile.ZipFile(archive_path) as archive:
                for item in manifest:
                    target = scratch / item['path']
                    if not target.resolve().is_relative_to(scratch.resolve()):
                        raise HTTPException(422, 'Unsafe restore destination.')
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(item['path']) as source, target.open('wb') as output:
                        shutil.copyfileobj(source, output, length=1024**2)
                    if target.suffix == '.sqlite3':
                        with closing(sqlite3.connect(target)) as db:
                            if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                                raise HTTPException(422, 'Restored SQLite database failed integrity verification.')
            # A recovered environment always requires a fresh sign-in; copied bearer sessions are never live.
            account_path = scratch / '.system' / 'accounts.sqlite3'
            if account_path.exists():
                with closing(sqlite3.connect(account_path)) as db:
                    with db:
                        db.execute('DELETE FROM sessions')
            if staging.exists():
                staging.rmdir()
            os.replace(scratch, staging)
        finally:
            if scratch.exists():
                shutil.rmtree(scratch)
    return {'restored': True, 'staging_name': staging.name, 'files': verified['files'], 'sessions_revoked': True,
            'live_store_changed': False, 'sha256': verified['sha256']}


def restore_backup(root, identifier, staging_name):
    if not re.fullmatch(r'staging-[A-Za-z0-9_-]{1,64}', staging_name):
        raise HTTPException(422, 'Use a staging name beginning staging- with 1–64 letters, digits, underscores or hyphens.')
    verification = verify_backup(root, identifier)
    recovery_root = Path(root).resolve() / '.system' / 'recovery'
    if not recovery_root.resolve().is_relative_to(Path(root).resolve()):
        raise HTTPException(422, 'The recovery staging directory must remain inside the protected data store.')
    return restore_archive(backup_path(root, identifier), recovery_root / staging_name,
                           live_root=root, expected_sha256=verification['sha256'])


def main():
    parser = argparse.ArgumentParser(description='Stopped-service backup, verification and clean staging restore.')
    parser.add_argument('action', choices=['backup', 'verify', 'restore'])
    parser.add_argument('--root', required=True)
    parser.add_argument('--archive')
    parser.add_argument('--staging')
    parser.add_argument('--sha256', help='Trusted archive checksum from the backup catalog; required for restore.')
    args = parser.parse_args()
    if args.action == 'backup':
        result = create_backup(args.root)
    elif args.action == 'verify':
        if not args.archive:
            parser.error('--archive is required')
        result = verify_archive(args.archive, args.sha256)
        result.pop('manifest', None)
    else:
        if not args.archive or not args.staging or not args.sha256:
            parser.error('--archive, --staging and trusted --sha256 are required')
        result = restore_archive(args.archive, args.staging, live_root=args.root, expected_sha256=args.sha256)
    print(json.dumps(result))

if __name__ == '__main__':
    main()
