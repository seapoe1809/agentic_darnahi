#!/usr/bin/env python3
"""Install and run Darnahi Agentic on Linux or macOS."""
import argparse
import getpass
import hashlib
import http.client
from importlib.util import find_spec
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import time
import venv


ROOT = Path(__file__).resolve().parent
MEDICAL_MODEL = 'medgemma2:latest'
EMBEDDING_MODEL = 'embeddinggemma-2:latest'


def run(*command, **kwargs):
    subprocess.run(command, cwd=ROOT, check=True, **kwargs)


def install_system(with_models):
    scanner_needed = 'DARNAHI_UPLOAD_SCANNER' not in os.environ
    tools = ['pdftotext', 'pdftoppm']
    if 'DARNAHI_TESSERACT' not in os.environ:
        tools.append('tesseract')
    if scanner_needed:
        tools.extend(('clamscan', 'freshclam'))
    missing = [tool for tool in tools if not shutil.which(tool)]
    need_ollama = with_models and not shutil.which('ollama')
    if platform.system() == 'Linux':
        if need_ollama:
            missing.extend(name for name in ('curl', 'zstd') if not shutil.which(name))
        if find_spec('ensurepip') is None:
            missing.append('python3-venv')
    if not missing and not need_ollama:
        return
    print('Missing tools: ' + ', '.join([*missing, *(['ollama'] if need_ollama else [])]))
    if not sys.stdin.isatty() or input('Install the missing tools now? [y/N] ').strip().lower() != 'y':
        raise RuntimeError('Install the listed prerequisites or use the Docker installer.')
    if platform.system() == 'Darwin':
        if not shutil.which('brew'):
            raise RuntimeError('Install Homebrew from https://brew.sh/ and rerun setup.')
        formulas = []
        if {'pdftotext', 'pdftoppm'}.intersection(missing):
            formulas.append('poppler')
        if 'tesseract' in missing:
            formulas.append('tesseract')
        if {'clamscan', 'freshclam'}.intersection(missing):
            formulas.append('clamav')
        if need_ollama:
            formulas.append('ollama')
        if platform.machine() == 'x86_64' and 'clamav' in formulas:
            print('Homebrew builds ClamAV from source on Intel Macs, which can take hours. '
                  'Press Ctrl+C to stop and use Docker instead (see mac/README.md).', flush=True)
        # The question above already covered this install, so Homebrew does not need to ask again.
        run('brew', 'install', *formulas, env={**os.environ, 'HOMEBREW_NO_ASK': '1'})
    elif platform.system() == 'Linux':
        if missing:
            if not shutil.which('apt-get'):
                raise RuntimeError('Install Poppler, Tesseract, and ClamAV with your distribution’s package manager.')
            prefix = () if os.geteuid() == 0 else ('sudo',)
            packages = []
            if {'pdftotext', 'pdftoppm'}.intersection(missing):
                packages.append('poppler-utils')
            if 'tesseract' in missing:
                packages.append('tesseract-ocr')
            if {'clamscan', 'freshclam'}.intersection(missing):
                packages.extend(('clamav', 'clamav-freshclam'))
            packages.extend(name for name in ('curl', 'zstd', 'python3-venv') if name in missing)
            run(*prefix, 'apt-get', 'update')
            run(*prefix, 'apt-get', 'install', '-y', *packages)
        if need_ollama:
            with tempfile.TemporaryDirectory(prefix='darnahi-setup-') as directory:
                installer = str(Path(directory) / 'install-ollama.sh')
                run('curl', '-fsSL', 'https://ollama.com/install.sh', '-o', installer)
                run('sh', installer)


def install_python():
    directory = ROOT / '.venv'
    python = directory / 'bin' / 'python'
    if not python.is_file():
        print('Creating the Darnahi Python environment.', flush=True)
        venv.EnvBuilder(with_pip=True).create(directory)
    fingerprint = hashlib.sha256((ROOT / 'requirements.txt').read_bytes()).hexdigest()
    stamp = directory / 'requirements.sha256'
    if not stamp.is_file() or stamp.read_text().strip() != fingerprint:
        run(str(python), '-m', 'pip', 'install', '-r', str(ROOT / 'requirements.txt'))
        stamp.write_text(fingerprint + '\n')
    return python


def configure_data():
    data = Path(os.environ.get('DARNAHI_DATA_DIR', ROOT / 'data')).expanduser().resolve()
    data.mkdir(parents=True, exist_ok=True, mode=0o700)
    for key, folder in (('DARNAHI_INSTANCE_PATH', 'instance'), ('DARNAHI_RECORD_ROOT', 'records')):
        directory = Path(os.environ.get(key, data / folder)).expanduser().resolve()
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.environ[key] = str(directory)
    return data


def initialize_admin():
    from darna import User, app, bcrypt, db

    with app.app_context():
        db.create_all()
        user = User.query.filter_by(username='ADMIN').first()
        if user is None:
            if not sys.stdin.isatty():
                raise RuntimeError('First-time setup needs an interactive terminal to set the ADMIN password.')
            while True:
                password = getpass.getpass('Choose the ADMIN password (12+ characters): ')
                if len(password) < 12 or len(password.encode()) > 72:
                    print('Use at least 12 characters and at most 72 UTF-8 bytes.')
                elif password != getpass.getpass('Confirm the ADMIN password: '):
                    print('Passwords did not match.')
                else:
                    break
            user = User(username='ADMIN', password=bcrypt.generate_password_hash(password).decode())
            db.session.add(user)
        for key in ('summary_dir', 'ocr_files', 'upload_dir'):
            Path(user.get_paths()[key]).mkdir(parents=True, exist_ok=True, mode=0o700)
        db.session.commit()
    print('The ADMIN account is ready.', flush=True)


def system_definitions():
    """clamscan adds the definitions' version after a slash when it finds them in its own folder."""
    result = subprocess.run(['clamscan', '--version'], capture_output=True, text=True)
    return result.returncode == 0 and '/' in result.stdout


def configure_scanner(data):
    if os.environ.get('DARNAHI_UPLOAD_SCANNER') or os.environ.get('DARNAHI_CLAMAV_DATABASE'):
        return
    database = data / 'clamav'
    if system_definitions():
        return
    database.mkdir(exist_ok=True, mode=0o700)
    os.environ['DARNAHI_CLAMAV_DATABASE'] = str(database)
    if any(database.glob('daily.c[lv]d')):
        return
    config = database / 'freshclam.conf'
    config.write_text(f'DatabaseOwner {getpass.getuser()}\nDatabaseDirectory "{database}"\n'
                      'DatabaseMirror database.clamav.net\n')
    print('Downloading ClamAV definitions.', flush=True)
    try:
        run('freshclam', '--config-file', str(config), '--datadir', str(database), timeout=300)
    except (OSError, subprocess.SubprocessError):
        print('ClamAV definitions are unavailable. Uploads require definitions. '
              'Retry setup later or check the ClamAV download endpoint.', file=sys.stderr)
    if not any(database.glob('daily.c[lv]d')) and system_definitions():
        # Homebrew's freshclam can save to its own folder instead, where clamscan finds them by itself.
        del os.environ['DARNAHI_CLAMAV_DATABASE']


def ollama_tags():
    host = os.environ.get('DARNAHI_OLLAMA_HOST', '127.0.0.1').strip('[]')
    port = int(os.environ.get('DARNAHI_OLLAMA_PORT', '11434'))
    connection = http.client.HTTPConnection(host, port, timeout=2)
    try:
        connection.request('GET', '/api/tags')
        response = connection.getresponse()
        if response.status == 200:
            return {row['name'] for row in json.loads(response.read())['models']}
    except (OSError, ValueError, KeyError, http.client.HTTPException):
        return None
    finally:
        connection.close()
    return None


def start_models():
    tags = ollama_tags()
    process = None
    env = {**os.environ, 'OLLAMA_HOST': '{}:{}'.format(
        os.environ.get('DARNAHI_OLLAMA_HOST', '127.0.0.1'), os.environ.get('DARNAHI_OLLAMA_PORT', '11434'))}
    try:
        if tags is None:
            if os.environ.get('DARNAHI_OLLAMA_HOST', '127.0.0.1') not in {'127.0.0.1', 'localhost', '[::1]'}:
                raise RuntimeError('The configured Ollama service could not be reached.')
            process = subprocess.Popen(['ollama', 'serve'], env=env)
            for _ in range(30):
                tags = ollama_tags()
                if tags is not None or process.poll() is not None:
                    break
                time.sleep(1)
        if tags is None:
            raise RuntimeError('Ollama did not start.')
        for name in (os.environ.get('DARNAHI_MEDICAL_MODEL', MEDICAL_MODEL),
                     os.environ.get('DARNAHI_EMBEDDING_MODEL', EMBEDDING_MODEL)):
            if name not in tags and (':' in name or name + ':latest' not in tags):
                run('ollama', 'pull', name, env=env)
        return process
    except BaseException:
        stop_models(process)
        raise


def stop_models(process):
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--init-only', action='store_true', help='Configure the ADMIN account and exit.')
    parser.add_argument('--skip-models', action='store_true', help='Use a separately managed Ollama service.')
    parser.add_argument('--verify', action='store_true', help='Run both synthetic Ollama harnesses before launch.')
    args = parser.parse_args()
    container = os.environ.get('DARNAHI_CONTAINER') == '1'
    if sys.version_info < (3, 10):
        raise RuntimeError('Use Python 3.10 or newer. Python 3.12 is the Docker build version.')
    if platform.system() == 'Windows':
        raise RuntimeError('Run windows/install.ps1 with Docker Desktop on Windows.')

    managed_models = not (container or args.skip_models or args.init_only)
    if not container and Path(sys.prefix).absolute() != ROOT / '.venv':
        install_system(managed_models)
        python = install_python()
        run(str(python), str(Path(__file__).resolve()), *sys.argv[1:])
        return
    os.umask(0o077)
    data = configure_data()
    initialize_admin()
    if args.init_only:
        return
    configure_scanner(data)
    ollama = start_models() if managed_models else None
    try:
        if args.verify:
            for harness in ('medgemma2_check.py', 'live_ollama_check.py'):
                run(sys.executable, str(ROOT / 'harnesses' / harness))
        bind = os.environ.get('DARNAHI_BIND', '0.0.0.0')
        print('Open http://localhost:3001 and sign in as ADMIN. Press Ctrl+C to stop.', flush=True)
        command = [sys.executable, '-m', 'gunicorn', '--config', str(ROOT / 'darna_gunicorn.py'),
                   '--workers', '1', '--threads', '4', '--timeout', '150', '--bind', f'{bind}:3001', 'darna:app']
        if container:
            os.execv(command[0], command)
        run(*command)
    finally:
        stop_models(ollama)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (OSError, RuntimeError, subprocess.CalledProcessError, ValueError) as error:
        sys.exit(f'Setup: {error}')
