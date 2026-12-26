"""Deterministic access to an authenticated account's existing record files."""
import errno
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath

from werkzeug.utils import secure_filename

MEDIA_TYPES = {
    '.pdf': ('PDF', 'application/pdf'),
    '.png': ('Image', 'image/png'),
    '.jpg': ('Image', 'image/jpeg'),
    '.jpeg': ('Image', 'image/jpeg'),
    '.gif': ('Image', 'image/gif'),
    '.webp': ('Image', 'image/webp'),
    '.xml': ('XML', None),
    '.dcm': ('DICOM', None),
    '.dicom': ('DICOM', None),
    '.txt': ('Text', None),
    '.csv': ('CSV', None),
    '.json': ('JSON', None),
}
PRIVATE_NAMES = {'medical_records.db', 'chart.json'}
RECORD_TYPES = ('Notes', 'Labs', 'Radiology reports', 'Other')
RECORD_PATTERNS = (
    ('Labs', re.compile(r'\b(?:lab(?:oratory)?\b|blood\s?(?:work|test)|urinalysis|pathology|microbiology|cbc|a1c|lipid panel|metabolic panel)\b')),
    ('Radiology reports', re.compile(r'\b(?:radiology|imaging|x[ -]?ray|ct\b|mri|ultrasound|sonogram|mammogram|radiograph|pet scan)\b')),
    ('Notes', re.compile(r'\b(?:notes?|visit summary|after visit summary|discharge summary|consultation)\b')),
)


def record_type(record):
    if record.kind == 'DICOM':
        return 'Radiology reports'
    fields, keywords = document_tags(record.tags)
    for candidate in (record.path.stem, record.name, fields.get('Type', ''), ' '.join(keywords)):
        text = re.sub(r'[_-]+', ' ', candidate.casefold())
        for label, pattern in RECORD_PATTERNS:
            if pattern.search(text):
                return label
    return 'Other'


def document_tags(tags):
    fields = {}
    keywords = []
    for tag in tags:
        key, separator, value = tag.partition(': ')
        if separator and key in {'Summary', 'Date', 'Type'}:
            fields[key] = value
        else:
            keywords.append(tag)
    return fields, keywords


class ScannerUnavailable(Exception):
    pass


@dataclass(frozen=True)
class Record:
    path: Path
    kind: str
    mime: str | None
    size: int
    modified: int
    name: str
    tags: tuple[str, ...] = ()

def record_path(directory, name):
    parts = name.split('/')
    if (len(name) > 255 or len(parts) > 20 or '\\' in name or '\0' in name or
            any(not part or part.startswith('.') or part.casefold() in PRIVATE_NAMES for part in parts)):
        raise ValueError('Choose a valid file or folder name.')
    path = directory
    if path.is_symlink():
        raise ValueError('This folder is unavailable.')
    for part in parts:
        path = path / part
        if path.is_symlink():
            raise ValueError('This folder is unavailable.')
    return path


def find_record(directory, name):
    try:
        path = record_path(directory, name)
    except ValueError:
        return None
    if not path.is_file():
        return None
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    kind, mime = MEDIA_TYPES.get(path.suffix.lower(), ('File', None))
    return Record(path, kind, mime, stat.st_size, stat.st_mtime_ns, name)


def forget_indexed_file(directory, name):
    """Remove a deleted file from the index older versions of Darnahi kept."""
    index = directory / 'medical_records.db'
    if index.is_file() and not index.is_symlink():
        try:
            with closing(sqlite3.connect(index, timeout=1)) as connection, connection:
                connection.execute('DELETE FROM files WHERE filename = ?', (name,))
        except sqlite3.Error:
            pass


def list_records(directory, search=''):
    if not directory.is_dir():
        return []
    term = search.casefold()
    metadata = {}
    index = directory / 'medical_records.db'
    if index.is_file() and not index.is_symlink():
        try:
            with closing(sqlite3.connect(f'{index.as_uri()}?mode=ro', uri=True, timeout=1)) as connection:
                rows = connection.execute('SELECT filename, embedded_metadata, ai_metadata FROM files')
                metadata = {name: (embedded, ai) for name, embedded, ai in rows}
        except sqlite3.Error:
            # A legacy index can be unavailable while the analyzer is rebuilding it.
            pass
    records = []
    for folder, children, files in os.walk(directory):
        children[:] = [child for child in children if not child.startswith('.')]
        for filename in files:
            name = (Path(folder) / filename).relative_to(directory).as_posix()
            embedded, ai = metadata.get(name, ('', ''))
            if term and term not in f'{name} {embedded or ""} {ai or ""}'.casefold():
                continue
            if record := find_record(directory, name):
                records.append(replace(record, tags=metadata_tags(ai)))
    return sorted(records, key=lambda record: (-record.modified, record.name.casefold()))


def metadata_tags(metadata):
    try:
        keywords = json.loads(metadata or '{}').get('keywords', [])
    except (ValueError, TypeError, AttributeError):
        return ()
    if not isinstance(keywords, list):
        return ()
    return tuple(dict.fromkeys(word.strip()[:60] for word in keywords if isinstance(word, str) and word.strip()))[:12]


MAX_FILE_BYTES = 25 * 1024 * 1024


def store_uploads(files, directory, scanner, second_directory=None, *, reserved_roots=()):
    if not files or len(files) > 150:
        raise ValueError('Choose between 1 and 150 files.')
    if directory.is_symlink():
        raise ValueError('This folder is unavailable.')
    directory.mkdir(parents=True, exist_ok=True)
    saved = {}
    published = []
    try:
        with tempfile.TemporaryDirectory(dir=directory, prefix='.upload-') as workspace:
            for index, file in enumerate(files):
                original = file.filename or ''
                record_path(directory, original)
                parts = [secure_filename(part) for part in PurePosixPath(original).parts]
                if parts[0].casefold() in reserved_roots:
                    raise ValueError('Rename the folder before uploading. This name is reserved by the app.')
                name = '/'.join(parts)
                path = record_path(directory, name)
                destinations = [path]
                if second_directory is not None:
                    destinations.append(record_path(second_directory, name))
                if name in saved or any(target.exists() for target in destinations):
                    raise FileExistsError
                staged = Path(workspace) / str(index)
                with open(staged, 'xb', opener=lambda path, flags: os.open(path, flags, 0o600)) as target:
                    file.save(target)
                    if not target.tell():
                        raise ValueError('The file is empty. Choose another file.')
                    if target.tell() > MAX_FILE_BYTES:
                        raise ValueError('Each file must be 25 MB or smaller.')
                saved[name] = staged, destinations

            scan_uploads(scanner, [staged for staged, _ in saved.values()])
            for staged, destinations in saved.values():
                for target in destinations:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        os.link(staged, target)
                    except OSError as issue:
                        if issue.errno != errno.EXDEV:
                            raise
                        with tempfile.NamedTemporaryFile(dir=target.parent, prefix='.upload-') as copy:
                            with staged.open('rb') as source:
                                shutil.copyfileobj(source, copy)
                            copy.flush()
                            os.link(copy.name, target)
                    published.append(target)
    except (ValueError, OSError, ScannerUnavailable) as issue:
        for path in reversed(published):
            path.unlink(missing_ok=True)
        if isinstance(issue, FileExistsError):
            raise FileExistsError('A file with this name is already saved. Rename the new file and try again.') from issue
        raise
    return list(saved)


def scan_uploads(scanner, files, timeout=120):
    try:
        command = [scanner, '--no-summary']
        if database := os.environ.get('DARNAHI_CLAMAV_DATABASE'):
            command.extend(['--database', database])
        result = subprocess.run([*command, *files], capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as issue:
        raise ScannerUnavailable from issue
    if result.returncode == 1:
        raise ValueError('A file did not pass the malware check. Choose another file.')
    if result.returncode != 0:
        raise ScannerUnavailable
