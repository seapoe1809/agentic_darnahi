"""Build encrypted record bundles and serve them from an isolated, one-use Gradio tunnel."""
import asyncio
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from threading import Event, Lock, Thread
from time import monotonic, sleep
from urllib.parse import urlsplit

import pyzipper

from records import document_tags


SHARE_MINUTES = 15
ARCHIVE_NAME = 'health-records.zip'


class ShareUnavailable(Exception):
    pass


def record_bytes(record):
    with record.path.open('rb') as source:
        before = os.fstat(source.fileno())
        if (before.st_size, before.st_mtime_ns) != (record.size, record.modified):
            raise ValueError('A selected record changed. Review the selection again.')
        data = source.read()
        after = os.fstat(source.fileno())
        if (after.st_size, after.st_mtime_ns) != (record.size, record.modified):
            raise ValueError('A selected record changed. Review the selection again.')
    return data


def build_archive(path, password, records, notes):
    """Write only ciphertext to disk. Keep original entries for download or printing."""
    pdfs = [(record, f'{index:03d}.pdf') for index, record in enumerate(records, 1)
            if record.path.suffix.lower() == '.pdf']
    with pyzipper.AESZipFile(path, 'w', compression=pyzipper.ZIP_DEFLATED, encryption=pyzipper.WZ_AES) as bundle:
        bundle.setpassword(password.encode())
        if pdfs:
            bundle.writestr('Indexed-records.pdf', indexed_pdf(pdfs))
        manifest = []
        for index, record in enumerate(records, 1):
            entry = f'{index:03d}{record.path.suffix.lower()}'
            bundle.writestr(entry, record_bytes(record))
            manifest.append(f'{entry} — {record.name}')
        for index, note in enumerate(notes, 1):
            entry = f'note-{index:03d}.txt'
            bundle.writestr(entry, f'{note.title}\n{note.recorded_at}\n\n{note.body}')
            manifest.append(f'{entry} — {note.title}')
        bundle.writestr('Contents.txt', '\n'.join(manifest))


def indexed_pdf(pdfs):
    try:
        import pymupdf as pdf
    except ImportError as issue:
        raise ShareUnavailable('Install the app dependencies to create the PDF index.') from issue

    rows_per_page = 11
    font = pdf.Font('cjk')
    with pdf.open() as merged:
        for offset in range(0, len(pdfs), rows_per_page):
            merged.new_page(width=720, height=760)
        for index, (record, entry) in enumerate(pdfs):
            data = record_bytes(record)
            try:
                with pdf.open(stream=data, filetype='pdf') as source:
                    if source.needs_pass or not source.page_count:
                        raise ValueError('A selected PDF is locked or empty. Share an unlocked copy.')
                    fields, tags = document_tags(record.tags)
                    summary = fields.get('Summary')
                    if not summary:
                        for page_number in range(min(source.page_count, 3)):
                            excerpt = ' '.join(source[page_number].get_text().split())
                            if excerpt:
                                first_sentence = re.split(r'(?<=[.!?])\s+', excerpt, maxsplit=1)[0]
                                summary = f'Excerpt: {first_sentence}'
                                break
                    target = merged.page_count
                    merged.insert_pdf(source)
            except (pdf.FileDataError, RuntimeError) as issue:
                raise ValueError('A selected PDF could not be merged. Check that it opens and try again.') from issue

            index_page = merged[index // rows_per_page]
            writer = pdf.TextWriter(index_page.rect)
            if index % rows_per_page == 0:
                writer.append((38, 48), 'Health records index', font=font, fontsize=22)
                writer.append((38, 72), 'Select a file name to jump to its first page.', font=font, fontsize=11)
            y = 108 + (index % rows_per_page) * 56
            title = pdf_line(f'{entry}  {record.name}', font, 12)
            writer.append((38, y), title, font=font, fontsize=12)
            writer.append((38, y + 15), pdf_line(
                f'Date: {fields.get("Date", "Unknown")}  |  Type: {fields.get("Type", "PDF")}  |  Page {target + 1}',
                font, 10), font=font, fontsize=10)
            writer.append((38, y + 28), pdf_line(
                summary or 'Summary unavailable. No readable text was found.', font, 10), font=font, fontsize=10)
            writer.append((38, y + 41), pdf_line(
                'Tags: ' + (', '.join(tags) or 'Unavailable'), font, 9), font=font, fontsize=9)
            writer.write_text(index_page)
            index_page.insert_link({'kind': pdf.LINK_GOTO, 'from': pdf.Rect(
                38, y - 12, 38 + font.text_length(title, fontsize=12), y + 3), 'page': target})
        return merged.tobytes(garbage=3, deflate=True)


def pdf_line(text, font, size):
    text = ' '.join(text.split())[:320]
    if font.text_length(text, fontsize=size) <= 644:
        return text
    width = 644 - font.text_length('…', fontsize=size)
    end = 0
    for length in font.char_lengths(text, fontsize=size):
        width -= length
        if width < 0:
            break
        end += 1
    return text[:end].rstrip() + '…'


def start_share(directory):
    """Wait for startup and reap the isolated server when it exits."""
    try:
        process = subprocess.Popen(
            [sys.executable, '-m', 'record_sharing', str(directory)],
            cwd=Path(__file__).resolve().parent, stdout=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as issue:
        raise ShareUnavailable('The temporary download server could not start.') from issue

    ready = directory / 'ready'
    deadline = monotonic() + 65
    started = False
    try:
        while process.poll() is None and monotonic() < deadline:
            if ready.is_file():
                url = ready.read_text()
                Thread(target=wait_for_share, args=(process, directory), daemon=True).start()
                started = True
                return url
            sleep(.1)
    except OSError as issue:
        raise ShareUnavailable('The temporary download link could not be read.') from issue
    finally:
        if not started and process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
    raise ShareUnavailable('Gradio could not open a share link. Check the server’s internet connection and try again.')


def wait_for_share(process, directory):
    process.wait()
    shutil.rmtree(directory, ignore_errors=True)


class OneUseDownload:
    def __init__(self, app, *, archive, path, finished, deadline):
        self.app = app
        self.archive = archive
        self.path = path
        self.finished = finished
        self.deadline = deadline
        self.lock = Lock()
        self.in_use = False

    async def __call__(self, scope, receive, send):
        from starlette.responses import HTMLResponse, Response, StreamingResponse

        if scope['type'] == 'lifespan' or (
                scope['type'] == 'http' and scope['path'] == '/gradio_api/startup-events'):
            return await self.app(scope, receive, send)
        if scope['type'] != 'http':
            return
        headers = {
            'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer',
            'X-Content-Type-Options': 'nosniff',
            'Content-Security-Policy': "default-src 'none'; form-action 'self'; frame-ancestors 'none'",
        }
        if scope['path'] != self.path:
            return await Response(status_code=404, headers=headers)(scope, receive, send)
        method = scope['method']
        with self.lock:
            available = not self.in_use and not self.finished.is_set() and monotonic() < self.deadline
            if method == 'POST' and available:
                self.in_use = True
        if not available:
            return await Response('This download is no longer available.', status_code=410, headers=headers)(
                scope, receive, send)
        if method == 'GET':
            page = ('<!doctype html><html lang="en"><meta charset="utf-8">'
                    '<meta name="viewport" content="width=device-width, initial-scale=1">'
                    '<title>Download health records</title><h1>Download health records</h1>'
                    '<p>This link can be used once. Ask the sender for the ZIP password.</p>'
                    '<form method="post"><button>Download encrypted ZIP</button></form></html>')
            return await HTMLResponse(page, headers=headers)(scope, receive, send)
        if method != 'POST':
            return await Response(status_code=405, headers=headers)(scope, receive, send)

        delivered = False

        async def track(message):
            nonlocal delivered
            await send(message)
            if message['type'] == 'http.response.body' and not message.get('more_body', False):
                delivered = True

        try:
            with self.archive.open('rb') as file:
                chunks = iter(lambda: file.read(256 * 1024), b'')
                headers.update({
                    'Content-Disposition': f'attachment; filename="{ARCHIVE_NAME}"',
                    'Content-Length': str(os.fstat(file.fileno()).st_size),
                })
                response = StreamingResponse(chunks, media_type='application/zip', headers=headers)
                await asyncio.wait_for(response(scope, receive, track), timeout=max(0, self.deadline - monotonic()))
        finally:
            with self.lock:
                if delivered:
                    self.finished.set()
                self.in_use = False


def serve_share(directory, *, public=True):
    import gradio as gr
    from starlette.middleware import Middleware

    finished = Event()
    token_path = '/download/' + secrets.token_urlsafe(32)
    deadline = monotonic() + SHARE_MINUTES * 60
    with gr.Blocks(analytics_enabled=False) as demo:
        pass
    try:
        _, local_url, share_url = demo.launch(
            share=public, server_name='127.0.0.1', prevent_thread_lock=True, inline=False,
            quiet=True, enable_monitoring=False, ssr_mode=False, _frontend=False,
            app_kwargs={'middleware': [Middleware(
                OneUseDownload, archive=directory / ARCHIVE_NAME, path=token_path,
                finished=finished, deadline=deadline)]},
        )
        base = share_url if public else local_url
        if not base or (public and urlsplit(base).scheme != 'https'):
            return
        temporary = directory / '.ready'
        temporary.write_text(base.rstrip('/') + token_path)
        temporary.replace(directory / 'ready')
        if finished.wait(max(0, deadline - monotonic())):
            # Allow the tunnel to flush the last bytes after the server finishes sending.
            sleep(2)
    finally:
        demo.close(verbose=False)


if __name__ == '__main__':
    directory = Path(sys.argv[1])

    def stop_share(_signal, _frame):
        raise SystemExit

    signal.signal(signal.SIGTERM, stop_share)
    try:
        serve_share(directory)
    finally:
        shutil.rmtree(directory, ignore_errors=True)
