"""Write one account's files, notes, chart and tracker entries to a ZIP the owner can keep, and read it back."""
import csv
import filecmp
import io
import json
import os
import re
import zlib
from datetime import date, datetime
from pathlib import Path

import pyzipper

# These formats are already compressed, so packing them again only costs time.
STORED_TYPES = {'.pdf', '.png', '.jpg', '.jpeg', '.gif', '.webp', '.zip', '.mp4', '.gz'}


def account_files(folder):
    """Yield (path, name in the ZIP) for every file except hidden ones and the second copies kept for OCR."""
    summary = folder / 'summary'
    for parent, children, names in os.walk(folder):
        children[:] = sorted(child for child in children if not child.startswith('.'))
        for name in sorted(names):
            path = Path(parent) / name
            if name.startswith('.') or path.is_symlink() or not path.is_file():
                continue
            relative = path.relative_to(folder)
            if relative.parts[0] == 'summary':
                yield path, ('Chartit/chart.json' if relative.as_posix() == 'summary/chart.json'
                             else 'Records/' + Path(*relative.parts[1:]).as_posix())
                continue
            if relative.parts[0] == 'ocr_files':
                original = summary / Path(*relative.parts[1:])
                if original.is_file() and filecmp.cmp(original, path, shallow=False):
                    continue
            yield path, 'Other files/' + relative.as_posix()


def chart_text(data):
    """Chartit answers as plain lines, for reading without Darnahi."""
    lines = []

    def walk(nodes, depth=0):
        for node in nodes:
            value = node.get('value')
            value = value.get('text', value.get('display', '')) if isinstance(value, dict) else value
            if node.get('items'):
                lines.append('  ' * depth + str(node.get('question', '')))
                walk(node['items'], depth + 1)
            elif value:
                lines.append('  ' * depth + f'{node.get("question", "")}: {value}')
    walk(data.get('items') or [])
    for key, section in (data.get('darnahiHistory') or {}).items():
        if section.get('text') or section.get('attachments'):
            lines += ['', f'{key.capitalize()} history', section.get('text', '')]
            lines += [f'Attached: {name}' for name in section.get('attachments') or []]
    return '\n'.join(lines).strip() + '\n'


def table_csv(columns, rows):
    text = io.StringIO()
    writer = csv.writer(text)
    writer.writerow(columns)
    writer.writerows(rows)
    return text.getvalue().encode('utf-8-sig')  # The marker lets Excel read accents correctly.


def write_backup(target, folder, notes, tables, password=''):
    """notes: (id, title, recorded_at, category, body). tables: (name, columns, rows). Returns the files left out."""
    skipped = []
    options = {'encryption': pyzipper.WZ_AES} if password else {}
    with pyzipper.AESZipFile(target, 'w', compression=pyzipper.ZIP_DEFLATED, **options) as bundle:
        if password:
            bundle.setpassword(password.encode())
        contents = ['Darnahi backup', datetime.now().strftime('%Y-%m-%d %H:%M'), '']
        count = 0
        for path, name in account_files(folder):
            stored = path.suffix.lower() in STORED_TYPES
            try:
                with path.open('rb') as source, bundle.open(entry(name, path, stored), 'w', force_zip64=True) as output:
                    while block := source.read(1024 * 1024):
                        output.write(block)
            except FileNotFoundError:  # Deleted while the backup was running.
                skipped.append(name)
                continue
            count += 1
            if name == 'Chartit/chart.json':
                try:
                    bundle.writestr('Chartit/chart.txt', chart_text(json.loads(path.read_text())))
                except (OSError, ValueError, AttributeError, TypeError):
                    skipped.append('Chartit/chart.txt')
        contents.append(f'Files: {count}, as you added them. Your chart is in the Chartit folder.')
        for number, title, recorded, category, body in notes:
            safe = re.sub(r'[^\w -]+', '', title).strip()[:60] or 'Note'
            bundle.writestr(f'Notes/{recorded[:10]} {safe} ({number}).txt', f'{title}\n{recorded}\n{category}\n\n{body}\n')
        contents.append(f'Notes: {len(notes)}')
        for name, columns, rows in tables:
            if rows:
                bundle.writestr(f'Trackers/{name}.csv', table_csv(columns, rows))
                contents.append(f'{name}: {len(rows)}')
        if skipped:
            contents += ['', 'Could not be included:', *skipped]
        contents += ['', 'Not included: your password, Darnabot conversations, and AI summaries.',
                     'To put this back, choose Restore a backup in Settings. CSV files open in any spreadsheet app.']
        bundle.writestr('Contents.txt', '\n'.join(contents) + '\n')
    return skipped


def entry(name, path, stored):
    changed = max(datetime.fromtimestamp(path.stat().st_mtime), datetime(1980, 1, 1))
    info = pyzipper.zipfile_aes.AESZipInfo(name, changed.timetuple()[:6])
    info.compress_type = pyzipper.ZIP_STORED if stored else pyzipper.ZIP_DEFLATED
    info.external_attr = 0o600 << 16
    return info


MAX_RESTORE = 8 * 1024 ** 3        # the ZIP itself, and separately everything unpacked from it
MAX_ENTRIES = 50_000
MAX_TEXT = 256 * 1024 ** 2         # one CSV, note or chart, which is read into memory


class RestoreError(ValueError):
    """The ZIP cannot be restored. The message is shown to the account owner."""


class Backup:
    """A checked backup ZIP. Nothing outside the staging folder is written here."""

    def __init__(self, stream, password=''):
        try:
            self.bundle = pyzipper.AESZipFile(stream)
        except (pyzipper.BadZipFile, OSError, ValueError):
            raise RestoreError('This file is not a ZIP. Choose the darnahi-backup ZIP you downloaded.') from None
        self.entries = [info for info in self.bundle.infolist() if not info.is_dir()]
        if 'Contents.txt' not in self.bundle.namelist():
            raise RestoreError('This ZIP is not a Darnahi backup. Choose the darnahi-backup ZIP you downloaded.')
        if any(info.flag_bits & 1 for info in self.entries):
            if not password:
                raise RestoreError('This backup is protected. Enter the password you chose when you downloaded it.')
            self.bundle.setpassword(password.encode())
        if len(self.entries) > MAX_ENTRIES or self.size > MAX_RESTORE:
            raise RestoreError('This backup is too large to restore here.')
        if not self.read('Contents.txt').startswith('Darnahi backup'):
            raise RestoreError('This ZIP is not a Darnahi backup. Choose the darnahi-backup ZIP you downloaded.')

    @property
    def size(self):
        return sum(info.file_size for info in self.entries)

    def open(self, name):
        try:
            return self.bundle.open(name)
        except RuntimeError:
            raise RestoreError('The backup password is not correct.') from None
        except (pyzipper.BadZipFile, NotImplementedError, OSError, zlib.error):
            raise RestoreError('This backup is damaged. Try another copy of it.') from None

    def blocks(self, name):
        try:
            with self.open(name) as source:
                while block := source.read(1024 * 1024):
                    yield block
        except (pyzipper.BadZipFile, EOFError, zlib.error):
            raise RestoreError('This backup is damaged. Try another copy of it.') from None

    def read(self, name):
        if self.bundle.getinfo(name).file_size > MAX_TEXT:
            raise RestoreError(f'{name} is too large to restore.')
        try:
            return b''.join(self.blocks(name)).decode('utf-8-sig')
        except UnicodeDecodeError:
            raise RestoreError(f'{name} is not readable text.') from None

    def files(self):
        """(entry name, 'summary' or '', path inside it, saved time) for each original file."""
        for info in self.entries:
            for prefix, root in (('Records/', 'summary'), ('Other files/', '')):
                if info.filename.startswith(prefix):
                    try:
                        saved = datetime(*info.date_time).timestamp()
                    except (ValueError, OverflowError):
                        saved = datetime.now().timestamp()
                    yield info.filename, root, info.filename[len(prefix):], saved

    def chart(self):
        if 'Chartit/chart.json' not in self.bundle.namelist():
            return None
        try:
            data = json.loads(self.read('Chartit/chart.json'))
            if not isinstance(data.get('items'), list) or not isinstance(data.get('darnahiHistory', {}), dict):
                raise ValueError
            chart_text(data)
        except (ValueError, AttributeError, TypeError) as issue:
            if isinstance(issue, RestoreError):
                raise
            raise RestoreError('The chart in this backup cannot be read.') from None
        return data

    def notes(self):
        """(title, date, time or None, category name, body) for each note."""
        for info in self.entries:
            if not info.filename.startswith('Notes/'):
                continue
            try:
                title, recorded, category, blank, body = self.read(info.filename).split('\n', 4)
                day, _, clock = recorded.partition('T')
                body = body.removesuffix('\n')
                if blank or not 1 <= len(title) <= 120 or not 1 <= len(body) <= 10_000:
                    raise ValueError
                yield title, date.fromisoformat(day), datetime.strptime(clock, '%H:%M').time() if clock else None, category, body
            except ValueError as issue:
                if isinstance(issue, RestoreError):
                    raise
                raise RestoreError(f'{info.filename} was changed and cannot be read as a note.') from None

    def table(self, name):
        """Rows of one tracker CSV as dictionaries of text, or an empty list."""
        entry_name = f'Trackers/{name}.csv'
        if entry_name not in self.bundle.namelist():
            return []
        csv.field_size_limit(MAX_TEXT)
        return list(csv.DictReader(io.StringIO(self.read(entry_name), newline='')))
