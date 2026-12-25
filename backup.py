"""Write one account's files, notes, chart and tracker entries to a ZIP the owner can keep."""
import csv
import filecmp
import io
import json
import os
import re
from datetime import datetime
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
                     'To put files back, add them in Records. CSV files open in any spreadsheet app.']
        bundle.writestr('Contents.txt', '\n'.join(contents) + '\n')
    return skipped


def entry(name, path, stored):
    changed = max(datetime.fromtimestamp(path.stat().st_mtime), datetime(1980, 1, 1))
    info = pyzipper.zipfile_aes.AESZipInfo(name, changed.timetuple()[:6])
    info.compress_type = pyzipper.ZIP_STORED if stored else pyzipper.ZIP_DEFLATED
    info.external_attr = 0o600 << 16
    return info
