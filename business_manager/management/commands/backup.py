"""Make one backup zip file with the database, website photos and receipts."""

import sqlite3
import tempfile
import zipfile
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connections
from django.utils import timezone


BACKUP_PREFIX = 'roonscapes-backup-'


class Command(BaseCommand):
    help = 'Back up the database, website photos and receipts into one zip file.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--target',
            help='Folder for the backup. Defaults to the BACKUP_DIR setting.',
        )
        parser.add_argument(
            '--keep',
            type=int,
            default=None,
            help='How many backups to keep. Defaults to the BACKUP_KEEP setting.',
        )

    def handle(self, *args, **options):
        target = Path(options['target'] or settings.BACKUP_DIR).expanduser()
        keep = options['keep'] if options['keep'] is not None else settings.BACKUP_KEEP
        if keep < 1:
            raise CommandError('Keep at least one backup (use 1 or more).')

        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise CommandError(f'Cannot create the backup folder {target}: {exc}') from exc
        if not target.is_dir():
            raise CommandError(f'The backup path is not a folder: {target}')

        stamp = timezone.localtime().strftime('%Y-%m-%d-%H%M%S')
        final_path = target / f'{BACKUP_PREFIX}{stamp}.zip'
        temp_path = target / f'{BACKUP_PREFIX}{stamp}.zip.part'
        if final_path.exists():
            raise CommandError(f'A backup with that name already exists: {final_path}')

        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                db_copy = Path(temp_dir) / 'db.sqlite3'
                self._copy_database(db_copy)
                with zipfile.ZipFile(temp_path, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
                    archive.write(db_copy, 'db.sqlite3')
                    file_count = 1
                    for label, folder in self._data_folders():
                        if not folder.is_dir():
                            continue
                        for path in sorted(folder.rglob('*')):
                            if not path.is_file():
                                continue
                            if target.resolve() in path.resolve().parents:
                                continue
                            archive.write(path, Path(label) / path.relative_to(folder))
                            file_count += 1
            temp_path.replace(final_path)
        except Exception:
            if temp_path.exists():
                temp_path.unlink()
            raise

        backups = sorted(target.glob(f'{BACKUP_PREFIX}*.zip'))
        for old in backups[:-keep]:
            try:
                old.unlink()
            except OSError:
                pass
        kept = sorted(target.glob(f'{BACKUP_PREFIX}*.zip'))
        size_mb = final_path.stat().st_size / (1024 * 1024)
        self.stdout.write(self.style.SUCCESS(
            f'Backup saved: {final_path} '
            f'({file_count} files, {size_mb:.1f} MB). '
            f'Kept {len(kept)} backup(s).'
        ))

    def _copy_database(self, dest_path):
        """Copy the live SQLite database safely while the site may be in use."""
        connection = connections['default']
        if connection.vendor != 'sqlite':
            raise CommandError('Backups support only the SQLite database this site uses.')
        connection.ensure_connection()
        dest = sqlite3.connect(dest_path)
        try:
            connection.connection.backup(dest)
        finally:
            dest.close()

    def _data_folders(self):
        base_dir = Path(settings.BASE_DIR)
        return [
            ('media', Path(settings.MEDIA_ROOT)),
            ('private_receipts', base_dir / 'private_receipts'),
        ]
