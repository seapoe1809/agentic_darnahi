##Sets up the flask server for viewing locally at {ip_address}:3001
#/* DARNA.HI
# * Copyright (c) 2023 Seapoe1809   <https://github.com/seapoe1809>
# * Copyright (c) 2023 pnmeka   <https://github.com/pnmeka>
# * 
# *
# *   This program is free software: you can redistribute it and/or modify
# *   it under the terms of the GNU General Public License as published by
# *   the Free Software Foundation, either version 3 of the License, or
# *   (at your option) any later version.
# *
# *   This program is distributed in the hope that it will be useful,
# *   but WITHOUT ANY WARRANTY; without even the implied warranty of
# *   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# *   GNU General Public License for more details.
# *
# *   You should have received a copy of the GNU General Public License
# *   along with this program. If not, see <http://www.gnu.org/licenses/>.
# */
import filecmp
import hashlib
import hmac
import io
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
import zipfile
from collections import defaultdict
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from time import time

import numpy as np
import pydicom
import qrcode
from flask import Request as FlaskRequest
from flask import (
    Flask, abort, flash, jsonify, make_response, redirect, render_template, request,
    send_file, session, url_for,
)
from flask_bcrypt import Bcrypt
from werkzeug.utils import secure_filename
from flask_login import LoginManager, UserMixin, current_user, login_required, login_user, logout_user
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.dialects.sqlite import insert

from ask_intelligence import ATTACHMENT_REFERENCE, attachment_context, read_attachment
from backup import MAX_RESTORE, Backup, RestoreError, account_files, write_backup
from chart_intelligence import TOPICS, chart_topics, demographic_fields, render_chart_facts
from health_mcp import HealthReadUnavailable, health_reads, make_grant, record_version
from local_assistant import ModelUnavailable, answer_question, draft_note, explain_excerpts, summarize_specialty, tag_document
from local_assistant import transcribe_image, plan_exercise, explain_glycemic, check_fodmap, gad7_support, reframe_thought
from local_assistant import strep_support, strep_question, apple_health_summary, fitbit_summary
import anxiety
import applehealth
import fitbit
import strep
import ibs
import measurements
from local_assistant import default_model, embedding_model, embed_texts, installed_agent_models, selected_model
from local_assistant import answer_with_codex, codex_model, compact_conversation
from medication_safety import allergy_conflict_question, find_conflicts
from record_intelligence import (
    AnalysisUnavailable, SUPPORTED_TYPES, extract_record, focused_excerpt, record_question, recorded_fact_question,
    readable_dates, relevant_excerpts, search_terms, share_space,
)
from records import (
    MAX_FILE_BYTES, RECORD_TYPES, ScannerUnavailable, document_tags, find_record, forget_indexed_file, list_records,
    record_path, record_type, scan_uploads, store_uploads,
)
from record_sharing import ARCHIVE_NAME, SHARE_MINUTES, ShareUnavailable, build_archive, start_share
from specialties import NOTE_CATEGORIES, SCOPES, bundled_package
from wellness import RECOMMENDATIONS, completion_score, recommended_items

BASE_DIR = Path(__file__).resolve().parent


class DarnahiRequest(FlaskRequest):
    """Large Apple Health, Fitbit and backup uploads spool to the instance folder (the /data volume in Docker), not /tmp."""

    def _get_file_stream(self, total_content_length, content_type, filename=None, content_length=None):
        if self.path == '/settings/restore':  # Python 3.10's in-memory upload object cannot be read as a ZIP.
            return tempfile.TemporaryFile(dir=app.instance_path, prefix='.upload-')
        if self.path in ('/modules/applehealth', '/modules/fitbit') and total_content_length and total_content_length > 32 * 1024 * 1024:
            directory = Path(app.instance_path) / 'apple_health'
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            return tempfile.TemporaryFile(dir=directory, prefix='.upload-')
        return super()._get_file_stream(total_content_length, content_type, filename, content_length)


app = Flask(__name__, instance_path=os.environ.get('DARNAHI_INSTANCE_PATH'))
app.request_class = DarnahiRequest
local_scanner = Path(app.instance_path) / 'clamav' / 'scan'
local_ocr = Path(app.instance_path) / 'tesseract' / 'ocr'
app.config.update(
    SQLALCHEMY_DATABASE_URI='sqlite:///users.db',
    RECORD_ROOT=Path(os.environ.get('DARNAHI_RECORD_ROOT', BASE_DIR)).resolve(),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    SESSION_COOKIE_SECURE=os.environ.get('DARNAHI_HTTPS') == '1',
    PERMANENT_SESSION_LIFETIME=timedelta(hours=2),
    SESSION_REFRESH_EACH_REQUEST=False,
    MAX_CONTENT_LENGTH=128 * 1024 * 1024,
    UPLOAD_SCANNER=os.environ.get(
        'DARNAHI_UPLOAD_SCANNER',
        shutil.which('clamscan') or (str(local_scanner) if local_scanner.is_file() else 'clamscan'),
    ),
    OCR_COMMAND=os.environ.get('DARNAHI_TESSERACT', shutil.which('tesseract') or
                               (str(local_ocr) if local_ocr.is_file() else 'tesseract')),
)


def session_key():
    configured = os.environ.get('DARNAHI_SECRET_KEY')
    if configured:
        if len(configured) < 32:
            raise ValueError('DARNAHI_SECRET_KEY must contain at least 32 characters')
        return configured
    directory = Path(app.instance_path)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / 'session.key'
    if not path.exists():
        with tempfile.NamedTemporaryFile(dir=directory) as temporary:
            temporary.write(secrets.token_hex(32).encode())
            temporary.flush()
            try:
                os.link(temporary.name, path)
            except FileExistsError:
                pass
    return path.read_text()


app.secret_key = session_key()
bcrypt = Bcrypt(app)
db = SQLAlchemy(app)
login_manager = LoginManager(app)
login_manager.login_view = 'login'


class User(db.Model, UserMixin):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True)
    password = db.Column(db.String(120))
    login_alias = db.relationship('AccountLogin', uselist=False)

    @property
    def login_name(self):
        return self.login_alias.name if self.login_alias else self.username

    def get_paths(self):
        legacy_roots = {'ADMIN': 'Health_files', 'USER1': 'Health_files2'}
        folder_name = legacy_roots.get(self.username, f'Health_files_{self.username}')
        folder = Path(app.config['RECORD_ROOT'])
        account = folder / folder_name
        if account.parent != folder or account.is_symlink():
            abort(404)
        return {
            'folderpath': str(account),
            'ocr_files': str(account / 'ocr_files'),
            'upload_dir': str(account / 'upload'),
            'summary_dir': str(account / 'summary'),
        }


class AccountLogin(db.Model):
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), primary_key=True)
    name = db.Column(db.String(80), nullable=False, unique=True)
    revision = db.Column(db.String(48), nullable=False, default=lambda: secrets.token_urlsafe(24))


class AssistantTurn(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    thread = db.Column(db.String(48), nullable=False)
    message = db.Column(db.Text, nullable=False)
    __table_args__ = (db.Index('assistant_turn_scope', 'user_id', 'thread', 'id'),)


class AssistantReply(db.Model):
    turn_id = db.Column(db.Integer, db.ForeignKey('assistant_turn.id'), primary_key=True)
    response = db.Column(db.Text, nullable=False)


class AssistantAttachment(db.Model):
    turn_id = db.Column(db.Integer, db.ForeignKey('assistant_turn.id'), primary_key=True)
    name = db.Column(db.String(255), nullable=False)
    chunks = db.Column(db.JSON, nullable=False)
    image = db.Column(db.Text)


class AssistantMemory(db.Model):
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), primary_key=True)
    thread = db.Column(db.String(48), primary_key=True)
    through_id = db.Column(db.Integer, nullable=False)
    summary = db.Column(db.Text, nullable=False)


class AssistantSource(db.Model):
    turn_id = db.Column(db.Integer, db.ForeignKey('assistant_turn.id'), primary_key=True)
    position = db.Column(db.Integer, primary_key=True)
    filename = db.Column(db.Text)
    page = db.Column(db.Integer)


class AssistantSourceVersion(db.Model):
    turn_id = db.Column(db.Integer, db.ForeignKey('assistant_turn.id'), primary_key=True)
    position = db.Column(db.Integer, primary_key=True)
    version = db.Column(db.String(50), nullable=False)


class RecordAnalysis(db.Model):
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), primary_key=True)
    filename = db.Column(db.Text, primary_key=True)
    modified = db.Column(db.BigInteger, nullable=False)
    size = db.Column(db.Integer, nullable=False)
    chunks = db.Column(db.Text, nullable=False)
    tags = db.Column(db.JSON, nullable=False)

    def matches(self, record):
        return record and self.modified == record.modified and self.size == record.size


class RecordVectors(db.Model):
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), primary_key=True)
    filename = db.Column(db.Text, primary_key=True)
    modified = db.Column(db.BigInteger, nullable=False)
    size = db.Column(db.Integer, nullable=False)
    model = db.Column(db.String(160), nullable=False)
    vectors = db.Column(db.LargeBinary, nullable=False)

    def matches(self, record):
        return (self.modified, self.size, self.model) == (record.modified, record.size, vector_recipe())


def vector_recipe():
    return f'{embedding_model()}:text-v2'


class AnalysisJob(db.Model):
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), primary_key=True)
    filename = db.Column(db.Text, primary_key=True)
    modified = db.Column(db.BigInteger, nullable=False)
    size = db.Column(db.Integer, nullable=False)
    state = db.Column(db.String(16), nullable=False, index=True)
    available = db.Column(db.Integer, nullable=False)
    attempts = db.Column(db.Integer, nullable=False, default=0)
    message = db.Column(db.String(250))


class PersonalNote(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    title = db.Column(db.String(120), nullable=False)
    body = db.Column(db.Text, nullable=False)
    date = db.Column(db.Date, nullable=False)
    time_entry = db.relationship('PersonalNoteTime', uselist=False, lazy='joined')

    @property
    def recorded_at(self):
        day = self.date.isoformat()
        return f'{day}T{self.time_entry.clock.strftime("%H:%M")}' if self.time_entry else day


class PersonalNoteTime(db.Model):
    note_id = db.Column(db.Integer, db.ForeignKey('personal_note.id'), primary_key=True)
    clock = db.Column(db.Time, nullable=False)


class PersonalNoteCategory(db.Model):
    note_id = db.Column(db.Integer, db.ForeignKey('personal_note.id'), primary_key=True)
    category = db.Column(db.String(40), nullable=False)


class SpecialtyAccess(db.Model):
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), primary_key=True)
    agent = db.Column(db.String(32), primary_key=True)
    version = db.Column(db.Integer, nullable=False)
    revision = db.Column(db.String(48), nullable=False)


class EnabledModule(db.Model):
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), primary_key=True)
    module = db.Column(db.String(40), primary_key=True)


class OllamaPreference(db.Model):
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), primary_key=True)
    model = db.Column(db.String(120), nullable=False)


class CodexPreference(db.Model):
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), primary_key=True)


def codex_enabled():
    return db.session.get(CodexPreference, current_user.id) is not None


def ollama_preference():
    if current_user.is_authenticated:
        row = db.session.get(OllamaPreference, current_user.id)
        return row.model if row else None
    return None


app.extensions['darnahi_ollama_preference'] = ollama_preference


class Measurement(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    kind = db.Column(db.String(10), nullable=False)
    taken = db.Column(db.DateTime, nullable=False)
    value = db.Column(db.Float, nullable=False)  # kg, systolic mmHg, or glucose mg/dL
    value2 = db.Column(db.Float)  # diastolic mmHg
    context = db.Column(db.String(20))  # glucose timing


class MeasurementSetting(db.Model):
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), primary_key=True)
    weight_unit = db.Column(db.String(2), nullable=False, default='kg')
    height_cm = db.Column(db.Float)


class GlucoseProfile(db.Model):
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), primary_key=True)
    diabetic = db.Column(db.Boolean, nullable=False, default=False)


class IbsEntry(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    kind = db.Column(db.String(10), nullable=False)  # food or symptom
    taken = db.Column(db.DateTime, nullable=False)
    meal = db.Column(db.String(12))
    food = db.Column(db.Text)
    bristol = db.Column(db.Integer)
    urgency = db.Column(db.Boolean, nullable=False, default=False)
    symptoms = db.Column(db.String(200), nullable=False, default='')
    severity = db.Column(db.Integer)
    note = db.Column(db.Text, nullable=False, default='')

    @property
    def symptom_keys(self):
        return [key for key in self.symptoms.split(',') if key in ibs.SYMPTOMS]


class AnxietyEntry(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    taken = db.Column(db.DateTime, nullable=False)
    suds = db.Column(db.Integer, nullable=False)
    suds_after = db.Column(db.Integer)
    trigger = db.Column(db.String(200), nullable=False, default='')
    thought = db.Column(db.Text, nullable=False, default='')
    helpers = db.Column(db.String(200), nullable=False, default='')
    note = db.Column(db.Text, nullable=False, default='')

    @property
    def helper_keys(self):
        return [key for key in self.helpers.split(',') if key in anxiety.HELPERS]


class Gad7Result(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    taken = db.Column(db.DateTime, nullable=False)
    answers = db.Column(db.String(7), nullable=False)
    score = db.Column(db.Integer, nullable=False)


class StrepCheck(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    taken = db.Column(db.DateTime, nullable=False)
    age = db.Column(db.String(8), nullable=False)
    criteria = db.Column(db.String(100), nullable=False, default='')
    history = db.Column(db.Boolean, nullable=False, default=False)
    red_flags = db.Column(db.String(100), nullable=False, default='')
    score = db.Column(db.Integer, nullable=False)


class StrepLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    taken = db.Column(db.DateTime, nullable=False)
    temp_c = db.Column(db.Float)
    temp_unit = db.Column(db.String(1), nullable=False, default='C')
    pain = db.Column(db.Integer)
    symptoms = db.Column(db.String(200), nullable=False, default='')
    test = db.Column(db.String(10), nullable=False, default='')
    antibiotic = db.Column(db.Boolean, nullable=False, default=False)
    note = db.Column(db.Text, nullable=False, default='')

    @property
    def symptom_keys(self):
        return [key for key in self.symptoms.split(',') if key in strep.DIARY_SYMPTOMS]


class AppleHealthImport(db.Model):
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), primary_key=True)
    state = db.Column(db.String(16), nullable=False, index=True)  # queued, running, ready, failed
    filename = db.Column(db.String(200), nullable=False, default='')
    uploaded = db.Column(db.DateTime, nullable=False)
    finished = db.Column(db.DateTime)
    available = db.Column(db.Integer, nullable=False, default=0)
    attempts = db.Column(db.Integer, nullable=False, default=0)
    routes = db.Column(db.Boolean, nullable=False, default=True)
    clinical = db.Column(db.Boolean, nullable=False, default=True)
    progress = db.Column(db.Integer, nullable=False, default=0)
    message = db.Column(db.String(300))
    summary = db.Column(db.Text)

    @property
    def details(self):
        return json.loads(self.summary) if self.summary else {}


class AppleHealthMetric(db.Model):
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), primary_key=True)
    metric = db.Column(db.String(80), primary_key=True)
    label = db.Column(db.String(120), nullable=False)
    unit = db.Column(db.String(40), nullable=False, default='')
    agg = db.Column(db.String(4), nullable=False)
    group = db.Column(db.String(16), nullable=False)
    days = db.Column(db.Integer, nullable=False)
    first = db.Column(db.Date, nullable=False)
    last = db.Column(db.Date, nullable=False)


class AppleHealthDay(db.Model):
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), primary_key=True)
    metric = db.Column(db.String(80), primary_key=True)
    day = db.Column(db.Date, primary_key=True)
    value = db.Column(db.Float, nullable=False)
    low = db.Column(db.Float)
    high = db.Column(db.Float)
    samples = db.Column(db.Integer, nullable=False, default=1)


class AppleHealthSleep(db.Model):
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), primary_key=True)
    night = db.Column(db.Date, primary_key=True)
    start = db.Column(db.DateTime)
    end = db.Column(db.DateTime)
    in_bed = db.Column(db.Float, nullable=False, default=0)
    asleep = db.Column(db.Float, nullable=False, default=0)
    core = db.Column(db.Float, nullable=False, default=0)
    deep = db.Column(db.Float, nullable=False, default=0)
    rem = db.Column(db.Float, nullable=False, default=0)
    awake = db.Column(db.Float, nullable=False, default=0)
    source = db.Column(db.String(120), nullable=False, default='')

    @property
    def total_asleep(self):
        # Older iPhone-only exports record time in bed but no sleep stages.
        return (self.asleep + self.core + self.deep + self.rem) or self.in_bed


class AppleHealthWorkout(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    activity = db.Column(db.String(80), nullable=False)
    start = db.Column(db.DateTime, nullable=False)
    minutes = db.Column(db.Float)
    distance_km = db.Column(db.Float)
    energy_kcal = db.Column(db.Float)
    heart_rate = db.Column(db.Float)
    source = db.Column(db.String(120), nullable=False, default='')
    route = db.Column(db.Text)
    route_km = db.Column(db.Float)

    @property
    def route_points(self):
        return json.loads(self.route) if self.route else None


APPLE_HEALTH_TABLES = (AppleHealthDay, AppleHealthMetric, AppleHealthSleep, AppleHealthWorkout)


class FitbitImport(db.Model):
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), primary_key=True)
    state = db.Column(db.String(16), nullable=False, index=True)  # queued, running, ready, failed
    filename = db.Column(db.String(200), nullable=False, default='')
    uploaded = db.Column(db.DateTime, nullable=False)
    finished = db.Column(db.DateTime)
    available = db.Column(db.Integer, nullable=False, default=0)
    attempts = db.Column(db.Integer, nullable=False, default=0)
    progress = db.Column(db.Integer, nullable=False, default=0)
    message = db.Column(db.String(300))
    summary = db.Column(db.Text)

    @property
    def details(self):
        return json.loads(self.summary) if self.summary else {}


class FitbitMetric(db.Model):
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), primary_key=True)
    metric = db.Column(db.String(80), primary_key=True)
    label = db.Column(db.String(120), nullable=False)
    unit = db.Column(db.String(40), nullable=False, default='')
    agg = db.Column(db.String(4), nullable=False)
    group = db.Column(db.String(16), nullable=False)
    days = db.Column(db.Integer, nullable=False)
    first = db.Column(db.Date, nullable=False)
    last = db.Column(db.Date, nullable=False)


class FitbitDay(db.Model):
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), primary_key=True)
    metric = db.Column(db.String(80), primary_key=True)
    day = db.Column(db.Date, primary_key=True)
    value = db.Column(db.Float, nullable=False)
    low = db.Column(db.Float)
    high = db.Column(db.Float)
    samples = db.Column(db.Integer, nullable=False, default=1)


class FitbitIntraday(db.Model):
    """Per day: 5-minute average heart rate (288 values) and steps per hour (24 values), as JSON."""
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), primary_key=True)
    day = db.Column(db.Date, primary_key=True)
    heart = db.Column(db.Text)
    steps = db.Column(db.Text)


class FitbitSleep(db.Model):
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), primary_key=True)
    night = db.Column(db.Date, primary_key=True)
    start = db.Column(db.DateTime, nullable=False)
    end = db.Column(db.DateTime, nullable=False)
    asleep = db.Column(db.Float, nullable=False, default=0)
    awake = db.Column(db.Float, nullable=False, default=0)
    in_bed = db.Column(db.Float, nullable=False, default=0)
    efficiency = db.Column(db.Float)
    deep = db.Column(db.Float, nullable=False, default=0)
    light = db.Column(db.Float, nullable=False, default=0)
    rem = db.Column(db.Float, nullable=False, default=0)
    wake = db.Column(db.Float, nullable=False, default=0)
    naps = db.Column(db.Integer, nullable=False, default=0)
    segments = db.Column(db.Text)

    @property
    def segment_list(self):
        return json.loads(self.segments) if self.segments else []


class FitbitExercise(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    activity = db.Column(db.String(80), nullable=False)
    start = db.Column(db.DateTime, nullable=False)
    minutes = db.Column(db.Float)
    distance_km = db.Column(db.Float)
    energy_kcal = db.Column(db.Float)
    heart_rate = db.Column(db.Float)
    steps = db.Column(db.Integer)


FITBIT_TABLES = (FitbitDay, FitbitMetric, FitbitIntraday, FitbitSleep, FitbitExercise)


class Immunization(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    person = db.Column(db.String(80), nullable=False)
    vaccine = db.Column(db.String(120), nullable=False)
    given = db.Column(db.Date, nullable=False)
    note = db.Column(db.Text, nullable=False, default='')
    attachment = db.Column(db.Text)
    detail = db.relationship('WellnessEntryDetail', uselist=False, lazy='joined')

    @property
    def kind(self):
        return self.detail.kind if self.detail else 'immunization'


class WellnessEntryDetail(db.Model):
    entry_id = db.Column(db.Integer, db.ForeignKey('immunization.id'), primary_key=True)
    kind = db.Column(db.String(16), nullable=False)
    recommendation = db.Column(db.String(32))


class WellnessProfile(db.Model):
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), primary_key=True)
    birth = db.Column(db.Date, nullable=False)
    sex = db.Column(db.String(16), nullable=False)


@login_manager.user_loader
def load_user(user_id):
    if not user_id.isdecimal():
        return None
    key = session.get('auth_revision', '')
    user = db.session.get(User, int(user_id))
    if user and hmac.compare_digest(key, password_revision(user)):
        return user
    return None


def password_revision(user):
    material = f'{user.password}\0{user.login_alias.revision}' if user.login_alias else user.password
    return hashlib.sha256(material.encode()).hexdigest()


def valid_username(username):
    return bool(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{2,31}', username))


def user_for_login(name):
    """Find the account whose sign-in name matches, ignoring letter case."""
    key = name.lower()
    ids = {alias.user_id for alias in AccountLogin.query.filter(func.lower(AccountLogin.name) == key)}
    ids.update(user.id for user in User.query.filter(func.lower(User.username) == key))
    users = [user for user in map(lambda user_id: db.session.get(User, user_id), ids)
             if user and user.login_name.lower() == key]
    exact = [user for user in users if user.login_name == name]
    # Accounts made before names were case-insensitive could differ only by case.
    return exact[0] if exact else users[0] if len(users) == 1 else None


def username_taken(name, user_id=None):
    """True when another account uses this name in any letter case."""
    key = name.lower()
    if key in {'admin', 'user1'} and not (user_id and db.session.get(User, user_id).username.lower() == key):
        return True
    alias = AccountLogin.query.filter(func.lower(AccountLogin.name) == key, AccountLogin.user_id != user_id).first()
    owner = User.query.filter(func.lower(User.username) == key, User.id != user_id).first()
    return bool(alias or owner)


@app.cli.command('upgrade-schema')
def upgrade_schema():
    """Create additive tables while preserving existing accounts and records."""
    db.create_all()


def csrf_token():
    if 'csrf' not in session:
        session['csrf'] = secrets.token_urlsafe(32)
    return session['csrf']


app.jinja_env.globals['csrf_token'] = csrf_token
app.jinja_env.filters['document_tags'] = document_tags


@app.context_processor
def appearance():
    preference = request.cookies.get('darnahi_theme')
    return {'display_theme': preference if preference in {'light', 'dark'} else None}


@app.before_request
def validate_request():
    if request.method == 'POST' and request.path == '/modules/applehealth':
        request.max_content_length = applehealth.MAX_UPLOAD
    elif request.method == 'POST' and request.path == '/modules/fitbit':
        request.max_content_length = fitbit.MAX_UPLOAD
    elif request.method == 'POST' and request.path == '/settings/restore':
        request.max_content_length = MAX_RESTORE
    if request.method in {'POST', 'PUT', 'PATCH', 'DELETE'}:
        sent = request.headers.get('X-CSRF-Token') or request.form.get('csrf_token', '')
        expected = session.get('csrf')
        if not expected or not hmac.compare_digest(sent.encode(), expected.encode()):
            abort(400, 'Refresh the page and try again.')


@app.after_request
def protect_responses(response):
    if request.endpoint != 'static':
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['X-Frame-Options'] = 'SAMEORIGIN'
    return response


@app.route('/login', methods=['GET', 'POST'])
def login():
    error = None
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')
        user = user_for_login(username)
        if user and 0 < len(password.encode()) <= 72 and bcrypt.check_password_hash(user.password, password):
            session.clear()
            session.permanent = True
            login_user(user)
            session['auth_revision'] = password_revision(user)
            session['thread'] = secrets.token_urlsafe(24)
            return redirect(url_for('home'), code=303)
        error = 'The username or password is incorrect. Try again.'
    return render_template('login.html', error=error), 401 if error else 200


@app.get('/protected')
@login_required
def protected():
    return redirect(url_for('home'))


@app.post('/logout')
@login_required
def logout():
    logout_user()
    session.clear()
    return redirect(url_for('login'), code=303)


@app.get('/')
@login_required
def home():
    quotes = list(json.loads((BASE_DIR / 'darnabot' / 'motivation.json').read_text()).values())
    return render_template('index.html', active='home', immunization_enabled=immunization_enabled(),
                           measurements_enabled=module_enabled(MEASUREMENTS), ibs_enabled=module_enabled(IBS),
                           anxiety_enabled=module_enabled(ANXIETY), strep_enabled=module_enabled(STREP),
                           applehealth_enabled=module_enabled(APPLE_HEALTH), fitbit_enabled=module_enabled(FITBIT),
                           motivation=quotes[date.today().toordinal() % len(quotes)])


@app.get('/settings')
@login_required
def settings():
    try:
        models = installed_agent_models()
        inventory_error = None
    except ModelUnavailable as error:
        models, inventory_error = {}, str(error)
    return render_template('settings.html', active='settings', ollama_models=models,
                           ollama_inventory_error=inventory_error, ollama_current=selected_model(),
                           ollama_saved=ollama_preference(), ollama_default=default_model(),
                           codex_model=codex_model(), codex_enabled=codex_enabled(),
                           can_stop_server='darnahi_stop' in app.extensions)


@app.post('/settings/theme')
@login_required
def save_theme():
    theme = request.form.get('theme')
    if theme not in {'light', 'dark', 'system'}:
        abort(400, 'Choose a display theme.')
    response = redirect(url_for('settings'), code=303)
    cookie = {'secure': app.config['SESSION_COOKIE_SECURE'], 'httponly': True, 'samesite': 'Lax'}
    if theme == 'system':
        response.delete_cookie('darnahi_theme', **cookie)
    else:
        response.set_cookie('darnahi_theme', theme, max_age=365 * 24 * 60 * 60, **cookie)
    return response


@app.post('/settings/stop-server')
@login_required
def stop_server():
    if current_user.username != 'ADMIN':
        abort(403)
    stop = app.extensions.get('darnahi_stop')
    if stop is None:
        abort(503, 'Start Darnahi with its launcher to enable remote shutdown.')
    response = make_response(render_template('server_stopping.html', active='settings'), 202)
    response.call_on_close(stop)
    return response


@app.post('/settings/assistant/provider')
@login_required
def save_assistant_provider():
    provider = request.form.get('provider')
    if provider == 'codex' and codex_model():
        db.session.execute(insert(CodexPreference).values(user_id=current_user.id).on_conflict_do_nothing())
        flash('OpenAI Codex enabled for general questions.')
    elif provider == 'ollama':
        CodexPreference.query.filter_by(user_id=current_user.id).delete()
        flash('Local Ollama selected for general questions.')
    else:
        abort(400, 'Choose a configured assistant provider.')
    db.session.commit()
    return redirect(url_for('settings'), code=303)


@app.post('/settings/assistant/codex/test')
@login_required
def test_codex_model():
    if not codex_enabled() or not codex_model():
        abort(403)
    try:
        answer_with_codex('Reply with the single word ready. This is a synthetic connection test.')
    except ModelUnavailable as error:
        flash(str(error))
    else:
        flash('OpenAI Codex responded to the synthetic connection test.')
    return redirect(url_for('settings'), code=303)


@app.post('/settings/ollama/model')
@login_required
def save_ollama_model():
    model = request.form.get('model', '')
    if model:
        try:
            available = installed_agent_models()
        except ModelUnavailable as error:
            flash(str(error))
            return redirect(url_for('settings'), code=303)
        if model not in available:
            flash('Choose an installed local model that supports tool calls.')
            return redirect(url_for('settings'), code=303)
        statement = insert(OllamaPreference).values(user_id=current_user.id, model=model)
        db.session.execute(statement.on_conflict_do_update(index_elements=['user_id'], set_={'model': model}))
    else:
        OllamaPreference.query.filter_by(user_id=current_user.id).delete()
    db.session.commit()
    flash('Local model preference saved.')
    return redirect(url_for('settings'), code=303)


@app.post('/settings/ollama/test')
@login_required
def test_local_model():
    try:
        answer_question('Reply with the single word ready. This is a connection test.')
    except ModelUnavailable as error:
        flash(str(error) or 'The local model did not respond.')
    else:
        flash('Ollama responded to the synthetic connection test.')
    return redirect(url_for('settings'), code=303)


@app.route('/settings/accounts/new', methods=['GET', 'POST'])
@login_required
def create_account():
    if current_user.username != 'ADMIN':
        abort(403)
    username = ''
    error = None
    status = 200
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')
        if not valid_username(username):
            error = 'Use 3 to 32 letters, numbers, hyphens, or underscores for the username.'
        elif len(password) < 12 or len(password.encode()) > 72:
            error = 'Use a password with at least 12 characters and at most 72 bytes.'
        elif password != request.form.get('confirm_password'):
            error = 'Enter the same password in both fields.'
        if error:
            status = 400
        elif username_taken(username):
            error = 'This username is already in use. Choose a different one.'
            status = 409
        else:
            user = User(username=username, password=bcrypt.generate_password_hash(password).decode())
            root = Path(app.config['RECORD_ROOT']) / f'Health_files_{username}'
            created = []
            try:
                db.session.add(user)
                db.session.flush()
                db.session.add(AccountLogin(user_id=user.id, name=username))
                db.session.flush()
                root.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                root.mkdir(mode=0o700)
                created.append(root)
                for name in ('upload', 'summary', 'ocr_files'):
                    directory = root / name
                    directory.mkdir(mode=0o700)
                    created.append(directory)
                db.session.commit()
            except (IntegrityError, FileExistsError):
                error = 'This username is already in use. Choose a different one.'
                status = 409
            except (OSError, SQLAlchemyError):
                app.logger.exception('Could not provision account storage')
                error = 'The server could not create the account. Try again.'
                status = 500
            else:
                flash(f'Account {username} created. It can now sign in.')
                return redirect(url_for('create_account'), code=303)
            finally:
                if status != 200:
                    db.session.rollback()
                    for directory in reversed(created):
                        try:
                            directory.rmdir()
                        except OSError:
                            app.logger.error('Could not remove an unused account directory')

    return render_template('create_account.html', active='settings', username=username, error=error), status


@app.route('/ask', methods=['GET', 'POST'])
@login_required
def ask():
    turns = AssistantTurn.query.filter_by(user_id=current_user.id, thread=session['thread'])
    error = None
    draft = ''
    if request.method == 'POST':
        if request.form.get('action') == 'clear':
            AssistantSourceVersion.query.filter(AssistantSourceVersion.turn_id.in_(turns.with_entities(AssistantTurn.id))).delete(synchronize_session=False)
            AssistantSource.query.filter(AssistantSource.turn_id.in_(turns.with_entities(AssistantTurn.id))).delete(synchronize_session=False)
            AssistantReply.query.filter(AssistantReply.turn_id.in_(turns.with_entities(AssistantTurn.id))).delete(synchronize_session=False)
            AssistantAttachment.query.filter(AssistantAttachment.turn_id.in_(
                turns.with_entities(AssistantTurn.id))).delete(synchronize_session=False)
            AssistantMemory.query.filter_by(user_id=current_user.id, thread=session['thread']).delete()
            turns.delete()
            db.session.commit()
            return redirect(url_for('ask'), code=303)
        draft = TOPICS.get(request.form.get('topic'), request.form.get('message', '').strip())
        if 1 <= len(draft) <= 2000:
            upload = request.files.get('attachment')
            use_codex = request.form.get('action') == 'codex' and not request.form.get('topic')
            if use_codex and not codex_enabled():
                abort(403)
            attachment = None
            try:
                if upload and upload.filename:
                    if use_codex:
                        raise ValueError('Send attachments with Ollama.')
                    attachment = read_attachment(upload, app.config['UPLOAD_SCANNER'], app.config['OCR_COMMAND'])
            except (ValueError, AnalysisUnavailable) as issue:
                error = str(issue)
            except (ScannerUnavailable, OSError):
                error = 'The server could not scan or read the attachment. Try again.'
            else:
                sources = []
                memory = None
                try:
                    response, sources, memory = answer_for_account(
                        draft, turns, use_codex=use_codex, attachment=attachment)
                except ModelUnavailable as issue:
                    response = None
                    flash(f'Your question was saved. {str(issue) or "The assistant is unavailable."}')
                turn = AssistantTurn(user_id=current_user.id, thread=session['thread'], message=draft)
                db.session.add(turn)
                db.session.flush()
                if attachment:
                    name, chunks, image = attachment
                    db.session.add(AssistantAttachment(turn_id=turn.id, name=name, chunks=chunks, image=image))
                if response:
                    db.session.add(AssistantReply(turn_id=turn.id, response=response))
                    db.session.add_all(AssistantSource(turn_id=turn.id, position=position, filename=filename, page=page)
                                       for position, (filename, page, _) in enumerate(sources))
                    db.session.add_all(AssistantSourceVersion(turn_id=turn.id, position=position, version=version)
                                       for position, (_, _, version) in enumerate(sources) if version is not None)
                if memory:
                    through_id, summary = memory
                    statement = insert(AssistantMemory).values(user_id=current_user.id, thread=session['thread'],
                                                               through_id=through_id, summary=summary)
                    db.session.execute(statement.on_conflict_do_update(
                        index_elements=['user_id', 'thread'], set_={'through_id': through_id, 'summary': summary},
                        where=AssistantMemory.through_id < through_id))
                db.session.commit()
                return redirect(url_for('ask'), code=303)
        else:
            error = 'Enter a question of up to 2,000 characters.'
    recent = turns.order_by(AssistantTurn.id.desc()).limit(20).all()[::-1]
    turn_ids = [turn.id for turn in recent]
    replies = {reply.turn_id: reply.response for reply in AssistantReply.query.filter(
        AssistantReply.turn_id.in_(turn_ids)
    )}
    citations = {}
    for source in AssistantSource.query.filter(AssistantSource.turn_id.in_(turn_ids)).order_by(AssistantSource.position):
        citations.setdefault(source.turn_id, []).append(source)
    versions = {(row.turn_id, row.position): row.version for row in AssistantSourceVersion.query.filter(
        AssistantSourceVersion.turn_id.in_(turn_ids))}
    attachments = dict(db.session.query(AssistantAttachment.turn_id, AssistantAttachment.name).filter(
        AssistantAttachment.turn_id.in_(turn_ids)).all())
    directory = account_directory('summary_dir')
    deleted_files = {source.filename for sources in citations.values() for source in sources
                     if source.filename and not find_record(directory, source.filename)}
    cited = {turn_id: cited_numbers(replies.get(turn_id, '')) for turn_id in turn_ids}
    return render_template('ask.html', active='ask', turns=recent, replies=replies, cited=cited,
                           cited_positions={turn_id: {number - 1 for number in numbers} for turn_id, numbers in cited.items()},
                           citations=citations, versions=versions, draft=draft, error=error, attachments=attachments,
                           codex_model=codex_model() if codex_enabled() else None,
                           deleted_files=deleted_files,
                           immunization_turns={turn.id for turn in recent if immunization_question(turn.message)},
                           immunization_enabled=immunization_enabled()), 400 if error else 200


def account_health_reads(calls, access=None):
    grant = make_grant(app.secret_key, user_id=current_user.id, revision=password_revision(current_user),
                       agent=access.agent if access else None, activation=access.revision if access else None)
    return health_reads(grant, instance=app.instance_path, record_root=app.config['RECORD_ROOT'], calls=calls)


def answer_for_account(question, turns, *, use_codex=False, attachment=None):
    previous = latest_attachment(turns) if not (attachment or use_codex) else None
    attached_question = bool(attachment or (previous and re.search(ATTACHMENT_REFERENCE, question, re.I)))
    if not attached_question:
        result = answer_from_records(question)
        if result is not None:
            return (*result, None)
    if use_codex:
        return answer_with_codex(question), [], None

    summary, recent, update = conversation_context(turns)
    context = {}
    if summary:
        context['memory'] = summary
    if recent:
        context['recent_turns'] = recent
    image = None
    if attachment:
        name, chunks, image = attachment
        context['attachment'] = attachment_context(name, chunks, question)
    elif previous:
        context['attachment'] = attachment_context(previous.name, previous.chunks, question)
        if attached_question or (recent and recent[-1].get('attachment') == previous.name):
            image = previous.image
    response = answer_question(question, context=context, image=image) if context else answer_question(question)
    return response, [], update


def latest_attachment(turns):
    return AssistantAttachment.query.filter(
        AssistantAttachment.turn_id.in_(turns.with_entities(AssistantTurn.id))
    ).order_by(AssistantAttachment.turn_id.desc()).first()


def conversation_context(turns):
    memory = db.session.get(AssistantMemory, (current_user.id, session['thread']))
    through_id, summary = (memory.through_id, memory.summary) if memory else (0, '')
    history = turns.outerjoin(AssistantReply, AssistantReply.turn_id == AssistantTurn.id).outerjoin(
        AssistantAttachment, AssistantAttachment.turn_id == AssistantTurn.id).with_entities(
        AssistantTurn.id, AssistantTurn.message, AssistantReply.response, AssistantAttachment.name
    ).filter(AssistantTurn.id > through_id)
    recent = history.order_by(AssistantTurn.id.desc()).limit(3).all()[::-1]

    def compact(row):
        turn = {'question': row.message[:300]}
        if row.response:
            turn['reply'] = row.response[:360]
        if row.name:
            turn['attachment'] = row.name
        return turn

    update = None
    if recent:
        older = history.filter(AssistantTurn.id < recent[0].id).order_by(AssistantTurn.id).limit(4).all()
        if len(older) == 4:
            try:
                summary = compact_conversation(summary, [compact(row) for row in older])
            except ModelUnavailable:
                questions = [row.message[:140] for row in older]
                summary = '\n'.join(filter(None, [summary[-350:], *questions]))
            update = (older[-1].id, summary)
        else:
            recent = older + recent
    return summary, [compact(row) for row in recent], update


def cited_numbers(answer):
    """Passage numbers in an answer, written as [1], [1, 2] or [1][2]."""
    return {int(number) for group in re.findall(r'\[(\d{1,2}(?:\s*,\s*\d{1,2})*)\]', answer)
            for number in group.split(',')}


def allergy_conflicts():
    """Compare documented allergies with medicines across Chartit and every analyzed record."""
    directory = account_directory('summary_dir')
    passages = []
    try:
        chart_data, = account_health_reads([('get_chart_section', {'sections': ['allergies', 'medications', 'history']})])
    except HealthReadUnavailable:
        chart_data = {'available': False}
    if chart_data['available']:
        for section, rows in chart_data['sections'].items():
            lead = 'Allergies: ' if section == 'allergies' else ''
            passages += [((None, None, None), lead + ' '.join(str(value) for value in row.values())) for row in rows]
    for analysis in RecordAnalysis.query.filter_by(user_id=current_user.id).order_by(RecordAnalysis.filename):
        record = find_record(directory, analysis.filename)
        if record and analysis.matches(record):
            passages += [((record.name, chunk['page'], record_version(record)), chunk['text'])
                         for chunk in json.loads(analysis.chunks)]
    conflicts = find_conflicts(passages)
    if not conflicts:
        return None
    citations, lines = [], []

    def cite(sources):
        for source in sources[:3]:
            if source not in citations:
                citations.append(source)
        return ''.join(f'[{citations.index(source) + 1}]' for source in sources[:3])

    for family, label, allergic, medicines in conflicts:
        named = ', '.join(f'{name} {cite(sources)}' for name, sources in medicines.items())
        lines.append(f'• Your records list an allergy in the {family} family {cite(allergic)}. '
                     f'They also mention {named} ({label}).')
    return ('Possible conflict found. Check with a clinician or pharmacist before taking this medicine.\n\n' + '\n'.join(lines) +
            '\n\nThis check covers common drug families only, and the records may be out of date.'), citations


def answer_from_records(question):
    if allergy_conflict_question(question) and (found := allergy_conflicts()):
        return found
    if immunization_question(question):
        if not immunization_enabled():
            return 'Enable the Wellness tracker in Optional modules to see your entries here.', []
        rows = immunization_entries().filter_by(person='Me').limit(30).all()
        if not rows:
            return 'There are no immunizations recorded for you in the Wellness tracker.', []
        return 'Your recorded immunizations\n\n' + '\n'.join(
            f'• {row.vaccine} · {row.given.isoformat()}' for row in rows
        ), []
    topics = chart_topics(question)

    def search():
        try:
            result, = account_health_reads([('search_records', {'query': question})])
        except HealthReadUnavailable:
            return 'The local record service is unavailable. You can still open and search your files in Records.', []
        matches = result['passages']
        if not matches:
            return ('No matching excerpts in the records Darnahi has read. In Records, choose Read new files, '
                    'then try the document name or a specific term.'), []
        # Each passage starts with its document date so "latest" questions pick the newest result.
        dates = {}
        for row in RecordAnalysis.query.filter(RecordAnalysis.user_id == current_user.id,
                                               RecordAnalysis.filename.in_({match['filename'] for match in matches})):
            dates[row.filename] = next((tag[6:] for tag in row.tags if isinstance(tag, str) and tag.startswith('Date: ')
                                        and tag[6:] != 'Unknown'), 'unknown')
        # Keep the local model's prompt near half a page: about 2,400 characters of excerpts in total.
        excerpts = [readable_dates(passage['excerpt']) for passage in matches]
        sizes = share_space([len(excerpt) for excerpt in excerpts], 2400)
        passages = [f'[{index}] (document date: {dates.get(passage["filename"], "unknown")}) '
                    f'{focused_excerpt(excerpt, question, size)}'
                    for index, (passage, excerpt, size) in enumerate(zip(matches, excerpts, sizes), start=1)]
        citations = [(passage['filename'], passage['page'], passage['version']) for passage in matches]
        if not re.match(r'^\s*(?:please\s+)?(?:search|find|list|show)\b', question, re.IGNORECASE):
            try:
                answer = explain_excerpts(question, passages)
                citations_used = cited_numbers(answer)
                if citations_used and citations_used <= set(range(1, len(passages) + 1)):
                    return answer, citations
            except ModelUnavailable:
                pass
        return 'Matching excerpts from your files\n\n' + '\n\n'.join(passages), citations

    if record_question(question) or (not topics and recorded_fact_question(question)):
        return search()
    if topics:
        try:
            chart_data, = account_health_reads([('get_chart_section', {'sections': list(topics)})])
        except HealthReadUnavailable:
            return 'The local record service is unavailable. You can still open Chartit.', [(None, None, None)]
        empty = not chart_data['available'] or not any(chart_data['sections'].get(topic) for topic in topics)
        if empty and RecordAnalysis.query.filter_by(user_id=current_user.id).first():
            # Nothing in Chartit for this question, so look in the analyzed records instead.
            answer, citations = search()
            if citations:
                return answer, citations
        if not chart_data['available']:
            return 'I could not read a saved Chartit form for this account.', [(None, None, None)]
        return render_chart_facts(chart_data['sections'], topics), [(None, None, None)]


def indexed_excerpts(directory, question, user_id):
    words = sorted(search_terms(question))[:12]
    analyses = RecordAnalysis.query.filter_by(user_id=user_id)
    vector_rows = RecordVectors.query.filter_by(user_id=user_id, model=vector_recipe())
    semantic = []
    if words and vector_rows.first():
        try:
            query = np.array(embed_texts([question], query=True)[0], dtype='<f4')
        except ModelUnavailable:
            pass
        else:
            query /= max(np.linalg.norm(query), 1e-12)
            for vector in vector_rows.yield_per(32):
                record = find_record(directory, vector.filename)
                if not record or not vector.matches(record):
                    continue
                values = np.frombuffer(vector.vectors, dtype='<f4')
                if not values.size or values.size % query.size:
                    continue
                scores = values.reshape(-1, query.size) @ query
                semantic.extend((float(score), vector.filename, int(index))
                                for index, score in enumerate(scores) if score >= .55)
    ranked = sorted(semantic, reverse=True)[:24]
    if not words:
        return []
    candidates = analyses.filter(db.or_(
        *(column.icontains(word, autoescape=True) for word in words
          for column in (RecordAnalysis.chunks, RecordAnalysis.filename, db.cast(RecordAnalysis.tags, db.Text)))
    )).order_by(RecordAnalysis.modified.desc()).limit(32).all()
    names = {name for _, name, _ in ranked} - {row.filename for row in candidates}
    if names:
        candidates.extend(analyses.filter(RecordAnalysis.filename.in_(names)).all())
    documents = {}
    for analysis in candidates:
        record = find_record(directory, analysis.filename)
        if analysis.matches(record):
            documents[record.name] = (replace(record, tags=tuple(analysis.tags)), json.loads(analysis.chunks))
    ranked_passages = {}
    ranks = {}
    for rank, (record, chunk) in enumerate(relevant_excerpts(question, documents.values())):
        key = record.name, chunk['page']
        ranked_passages[key] = record, chunk
        ranks[key] = 1 / (4 + rank)
    seen = set()
    for _, name, index in ranked:
        if name in documents:
            record, chunks = documents[name]
            if index < len(chunks):
                chunk = chunks[index]
                key = name, chunk['page']
                if key in seen:
                    continue
                ranked_passages.setdefault(key, (record, chunk))
                ranks[key] = ranks.get(key, 0) + 1 / (5 + len(seen))
                seen.add(key)
    # Five passages let cross-document questions (allergy vs prescription, trends) see enough records.
    return [ranked_passages[key] for key in sorted(ranks, key=ranks.get, reverse=True)[:5]]


@app.get('/gradio_user')
@login_required
def gradio_user():
    return redirect(url_for('ask'))


def account_directory(key='folderpath', account=None):
    path = Path((current_user if account is None else account).get_paths()[key])
    if path.is_symlink():
        abort(404)
    return path


def account_entry(directory, relative):
    parts = Path(relative).parts
    if not parts or any(part.startswith('.') for part in parts):
        abort(404)
    candidate = directory / relative
    if not candidate.resolve().is_relative_to(directory.resolve()) or candidate.is_symlink():
        abort(404)
    return candidate


@app.get('/folder', defaults={'relative': ''})
@app.get('/folder/<path:relative>')
@login_required
def folder_index(relative):
    directory = account_directory()
    path = account_entry(directory, relative) if relative else directory
    if path.is_file():
        return send_file(path, as_attachment=True)
    if not path.is_dir() and relative:
        abort(404)
    files = []
    if path.is_dir():
        for child in sorted(path.iterdir(), key=lambda entry: (not entry.is_dir(), entry.name.casefold())):
            if not child.name.startswith('.') and not child.is_symlink():
                files.append((child.name, (Path(relative) / child.name).as_posix(), child.is_dir()))
    parent = Path(relative).parent.as_posix() if relative else ''
    parent = '' if parent == '.' else parent
    return render_template('folder_index.html', active='records', files=files, folder=path.name if relative else '', parent=parent,
                           deletable=deletable_file)


def deletable_file(relative):
    """Files outside Records can be deleted from the folder list. Records are deleted from their own page."""
    return Path(relative).parts[0].casefold() not in {'summary', 'ocr_files'}


@app.post('/folder/<path:relative>/delete')
@login_required
def delete_account_file(relative):
    path = account_entry(account_directory(), relative)
    if not deletable_file(relative) or not path.is_file():
        abort(404)
    path.unlink()
    flash('File deleted.')
    parent = Path(relative).parent.as_posix()
    return redirect(url_for('folder_index', relative='' if parent == '.' else parent), code=303)


@app.get('/<path:filename>')
@login_required
def serve_file(filename):
    path = account_entry(account_directory(), filename)
    if not path.is_file():
        abort(404)
    return send_file(path, as_attachment=True)


def note_query():
    return PersonalNote.query.filter_by(user_id=current_user.id)


def ordered_notes(query):
    return query.outerjoin(PersonalNoteTime).order_by(PersonalNote.date.desc(), PersonalNoteTime.clock.desc(),
                                                     PersonalNote.id.desc())


def append_chart_context(draft):
    topics = ('history', 'medications')
    chart, = account_health_reads([('get_chart_section', {'sections': list(topics)})])
    if not chart['available']:
        return draft, 'No saved Chartit history or medications were available.'
    facts = chart['sections']
    sections = []
    for topic in topics:
        if not facts[topic]:
            continue
        heading, *entries = render_chart_facts(facts, (topic,)).splitlines()
        section = heading
        for entry in entries:
            if len(section) + len(entry) + 1 > 800:
                break
            section += '\n' + entry
        if section != heading:
            sections.append(section)
    if not sections:
        return draft, 'No Chartit history or medications were available to include in the draft.'
    return draft + '\n\nFrom Chartit\n\n' + '\n\n'.join(sections), None


@app.get('/summary/')
@login_required
def dicom_files():
    search = request.args.get('search', '').strip()[:120]
    directory = account_directory('summary_dir')
    if search:
        analyses = RecordAnalysis.query.filter_by(user_id=current_user.id).filter(
            db.or_(RecordAnalysis.chunks.icontains(search, autoescape=True),
                   db.cast(RecordAnalysis.tags, db.Text).icontains(search, autoescape=True))).all()
    else:
        analyses = RecordAnalysis.query.filter_by(user_id=current_user.id).all()
    records = {record.name: record for record in list_records(directory, search)}
    for analysis in analyses:
        if (record := records.get(analysis.filename) or find_record(directory, analysis.filename)) and analysis.matches(record):
            records[record.name] = replace(record, tags=tuple(analysis.tags) or record.tags)
    records = sorted(records.values(), key=lambda record: (-record.modified, record.name.casefold()))
    notes = note_query()
    if search:
        notes = notes.filter(db.or_(PersonalNote.title.icontains(search, autoescape=True), PersonalNote.body.icontains(search, autoescape=True)))
    grouped = {kind: defaultdict(list) for kind in RECORD_TYPES}
    for note in ordered_notes(notes):
        grouped['Notes'][note.date].append((note, None))
    for record in records:
        day = datetime.fromtimestamp(record.modified // 1_000_000_000).date()
        grouped[record_type(record)][day].append((None, record))
    groups = [(kind, sorted(days.items(), reverse=True)) for kind, days in grouped.items() if days]
    return render_template('summary.html', active='records', groups=groups, search=search)


@app.post('/summary/index')
@login_required
def index_existing_records():
    count = queue_missing_vectors(current_user.id, account_directory('summary_dir'))
    flash(f'Files waiting to be read: {count}. This can take a few minutes.' if count
          else 'Nothing new to read. Your files are ready or already waiting.')
    return redirect(url_for('dicom_files'), code=303)


def queue_missing_vectors(user_id, directory):
    records = list_records(directory)
    existing = {job.filename: job for job in AnalysisJob.query.filter_by(user_id=user_id)}
    vectors = {row.filename: row for row in RecordVectors.query.filter_by(user_id=user_id).options(
        db.defer(RecordVectors.vectors))}
    analyses = {row.filename: row for row in RecordAnalysis.query.filter_by(user_id=user_id).options(
        db.defer(RecordAnalysis.chunks))}
    count = 0
    for record in records:
        if record.path.suffix.casefold() not in SUPPORTED_TYPES:
            continue
        job = existing.get(record.name)
        if job and (job.modified, job.size) == (record.modified, record.size):
            vector = vectors.get(record.name)
            analysis = analyses.get(record.name)
            has_metadata = analysis and analysis.matches(record) and 'Summary' in document_tags(analysis.tags)[0]
            if job.state in {'queued', 'running', 'retry'} or (
                    job.state == 'ready' and vector and vector.matches(record) and has_metadata):
                continue
        enqueue_analysis(user_id, record)
        count += 1
    db.session.commit()
    return count


@app.cli.command('rebuild-vector-index')
def rebuild_vector_index():
    """Queue all existing medical records lacking current embeddings or tags."""
    db.create_all()
    queued = sum(queue_missing_vectors(user.id, account_directory('summary_dir', user)) for user in User.query.all())
    print(f'Queued {queued} medical files for {embedding_model()}.')


@app.route('/notes/new', methods=['GET', 'POST'])
@app.route('/notes/<int:note_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_note(note_id=None):
    note = note_query().filter_by(id=note_id).first_or_404() if note_id is not None else None
    category = db.session.get(PersonalNoteCategory, note.id) if note else None
    values = {
        'title': note.title if note else '', 'body': note.body if note else '',
        'date': (note.date if note else date.today()).isoformat(),
        'time': (note.time_entry.clock.strftime('%H:%M') if note.time_entry else '') if note else datetime.now().strftime('%H:%M'),
        'category': category.category if category else 'general',
    }
    initial_category = request.args.get('category')
    if note is None and initial_category in NOTE_CATEGORIES:
        values['category'] = initial_category
    error = preview = None
    include_chart = request.method == 'GET' or request.form.get('include_chart') == '1'
    chart_status = None
    status = 200
    if request.method == 'POST':
        values = {name: request.form.get(name, 'general' if name == 'category' else '').strip() for name in values}
        action = request.form.get('action', 'save')
        try:
            record_date = date.fromisoformat(values['date'])
            record_time = datetime.strptime(values['time'], '%H:%M').time() if values['time'] else None
            if not 1 <= len(values['title']) <= 120 or not 1 <= len(values['body']) <= 10000 or values['category'] not in NOTE_CATEGORIES:
                raise ValueError
        except ValueError:
            error, status = 'Enter a title, a valid date and time, a category, and a note of up to 10,000 characters.', 400
        else:
            if action == 'draft':
                if len(values['body']) > 3000:
                    error, status = 'Local drafting accepts up to 3,000 characters. You can save the longer note as written.', 400
                else:
                    try:
                        preview = draft_note(values['title'], values['date'], NOTE_CATEGORIES[values['category']], values['body'])
                    except ModelUnavailable:
                        error, status = 'The local model could not draft this note. Your text is still here. Try again or save it as written.', 503
                    else:
                        if include_chart:
                            try:
                                preview, chart_status = append_chart_context(preview)
                            except HealthReadUnavailable:
                                chart_status = 'Chartit is temporarily unavailable. This draft uses your note text.'
            elif action == 'use-draft':
                revised = request.form.get('draft', '').strip()
                if 1 <= len(revised) <= 5000:
                    values['body'] = revised
                else:
                    error, status = 'Enter draft text or keep the original note.', 400
            elif action == 'save':
                if note is None:
                    note = PersonalNote(user_id=current_user.id)
                    db.session.add(note)
                note.title, note.body, note.date = values['title'], values['body'], record_date
                db.session.flush()
                db.session.merge(PersonalNoteCategory(note_id=note.id, category=values['category']))
                if record_time is not None:
                    db.session.merge(PersonalNoteTime(note_id=note.id, clock=record_time))
                elif note.time_entry:
                    db.session.delete(note.time_entry)
                db.session.commit()
                flash('Note saved.')
                return redirect(url_for('view_note', note_id=note.id), code=303)
            else:
                abort(400)
    return render_template('note_edit.html', active='records', note=note, values=values, error=error,
                           preview=preview, include_chart=include_chart, chart_status=chart_status,
                           categories=NOTE_CATEGORIES, previous=ordered_notes(note_query()).all()), status


@app.get('/notes/<int:note_id>')
@login_required
def view_note(note_id):
    note = note_query().filter_by(id=note_id).first_or_404()
    return render_template('note_view.html', active='records', note=note)


@app.post('/notes/<int:note_id>/delete')
@login_required
def delete_note(note_id):
    note = note_query().filter_by(id=note_id).first_or_404()
    PersonalNoteTime.query.filter_by(note_id=note.id).delete()
    PersonalNoteCategory.query.filter_by(note_id=note.id).delete()
    db.session.expire(note)
    db.session.delete(note)
    db.session.commit()
    flash('Note deleted.')
    return redirect(url_for('dicom_files'), code=303)


@app.get('/summary/<path:filename>')
@login_required
def display_file(filename):
    record = find_record(account_directory('summary_dir'), filename)
    if not record:
        abort(404)
    if (version := request.args.get('version')) and version != record_version(record):
        abort(409, 'This record changed after it was cited. Find the latest version in Records.')
    if request.args.get('download'):
        return send_file(record.path, as_attachment=True, download_name=record.path.name)
    if request.args.get('preview'):
        if record.mime is None:
            abort(404)
        response = send_file(record.path, mimetype=record.mime)
        response.headers['Content-Security-Policy'] = "default-src 'none'; sandbox"
        return response
    text = None
    slices = None
    if record.path.suffix.lower() in {'.txt', '.xml', '.csv', '.json'}:
        with record.path.open('rb') as file:
            text = file.read(24_001).decode('utf-8', errors='replace')
    if record.kind == 'DICOM':
        try:
            dataset = pydicom.dcmread(record.path, stop_before_pixels=True)
            slices = int(dataset.get('NumberOfFrames', 1))
        except (ValueError, OSError):
            pass
    analysis = db.session.get(RecordAnalysis, (current_user.id, record.name))
    job = db.session.get(AnalysisJob, (current_user.id, record.name))
    is_analyzed = bool(analysis and analysis.matches(record))
    return render_template('record_view.html', active='records', record=record, text=text, slices=slices,
                           can_analyze=record.path.suffix.casefold() in SUPPORTED_TYPES,
                           tags=analysis.tags if is_analyzed else (), is_analyzed=is_analyzed,
                           job=job if job and (job.modified, job.size) == (record.modified, record.size) else None)


@app.post('/summary/<path:filename>/analyze')
@login_required
def analyze_record(filename):
    directory = account_directory('summary_dir')
    record = find_record(directory, filename)
    if not record:
        abort(404)
    if record.path.suffix.casefold() not in SUPPORTED_TYPES:
        abort(422, 'This file type cannot be analyzed.')
    enqueue_analysis(current_user.id, record)
    db.session.commit()
    flash('Darnahi will read this file shortly.')
    return redirect(url_for('display_file', filename=filename), code=303)


@app.post('/summary/<path:filename>/delete')
@login_required
def delete_record(filename):
    """Delete a record, its second copy, everything read from it, and the links to it."""
    directory = account_directory('summary_dir')
    record = find_record(directory, filename)
    if not record:
        abort(404)
    mirror = account_directory('ocr_files')
    try:
        unlink_chart_attachment(directory, record.name)
        for root in (mirror, directory):
            if copy := find_record(root, record.name):
                copy.path.unlink(missing_ok=True)
                for folder in copy.path.parents:
                    if folder == root or any(folder.iterdir()):
                        break
                    folder.rmdir()
    except (OSError, ValueError):
        flash('The file could not be deleted. Ask your server administrator to check storage and permissions.')
        return redirect(url_for('display_file', filename=filename), code=303)
    for table in (AnalysisJob, RecordAnalysis, RecordVectors):
        table.query.filter_by(user_id=current_user.id, filename=record.name).delete()
    Immunization.query.filter_by(user_id=current_user.id, attachment=record.name).update({'attachment': None})
    db.session.commit()
    forget_indexed_file(directory, record.name)
    flash('File deleted.')
    return redirect(url_for('dicom_files'), code=303)


def enqueue_analysis(user_id, record):
    values = dict(user_id=user_id, filename=record.name, modified=record.modified, size=record.size,
                  state='queued', attempts=0, available=int(time()), message=None)
    current = AnalysisJob
    db.session.execute(insert(current).values(**values).on_conflict_do_update(
        index_elements=['user_id', 'filename'],
        set_={key: value for key, value in values.items() if key not in {'user_id', 'filename'}},
        where=db.or_(current.state != 'running', current.modified != record.modified, current.size != record.size),
    ))


def run_analysis_job():
    """Claim and process one job. The lease makes a stopped worker safe to restart."""
    now = int(time())
    jobs = AnalysisJob.query
    job = jobs.filter(AnalysisJob.state.in_(('queued', 'retry', 'running')),
                      AnalysisJob.available <= now).order_by(AnalysisJob.available).first()
    if job is None:
        return False
    user_id, name, modified, size, attempts = job.user_id, job.filename, job.modified, job.size, job.attempts + 1
    lease = now + 1200
    target = jobs.filter_by(user_id=user_id, filename=name, modified=modified, size=size)
    if not target.filter_by(state=job.state, available=job.available).update(
        {'state': 'running', 'available': lease, 'attempts': attempts}, synchronize_session=False
    ):
        db.session.rollback()
        return True
    db.session.commit()
    claimed = target.filter_by(state='running', available=lease, attempts=attempts)

    def finish(state, message=None, delay=0):
        claimed.update({'state': state, 'message': message, 'available': int(time()) + delay}, synchronize_session=False)
        db.session.commit()

    owner = db.session.get(User, user_id)
    if not owner:
        finish('failed', 'The account is unavailable.')
        return True
    try:
        directory = Path(owner.get_paths()['summary_dir'])
        record = find_record(directory, name) if not directory.is_symlink() else None
        if not record or (modified, size) != (record.modified, record.size):
            finish('failed', 'The original changed or is unavailable. Queue it again if it still exists.')
            return True
        if size > MAX_FILE_BYTES:
            raise AnalysisUnavailable('This file exceeds the local analysis size limit.')
        saved = db.session.get(RecordAnalysis, (user_id, name))
        existing_tags = ()
        if saved and saved.matches(record):
            chunks = json.loads(saved.chunks)
            existing_tags = tuple(saved.tags)
            db.session.rollback()
        else:
            db.session.rollback()
            chunks, keywords = extract_record(record.path, app.config['OCR_COMMAND'], transcribe_image)
            if find_record(directory, name) != record:
                raise AnalysisUnavailable('The file changed during analysis. Queue it again.')
            if not claimed.first():
                return True
            values = dict(user_id=user_id, filename=name, modified=modified, size=size,
                          chunks=json.dumps(chunks, ensure_ascii=False), tags=keywords)
            db.session.execute(insert(RecordAnalysis).values(**values).on_conflict_do_update(
                index_elements=['user_id', 'filename'],
                set_={key: values[key] for key in ('modified', 'size', 'chunks', 'tags')},
            ))
            db.session.commit()
    except (AnalysisUnavailable, OSError) as error:
        finish('failed', str(error) if isinstance(error, AnalysisUnavailable) else 'The record could not be read.')
        return True

    problems = []
    if attempts == 1 or 'Summary' not in document_tags(existing_tags)[0]:
        try:
            tags = tag_document([chunk['text'][:1000] for chunk in chunks[:4]])
        except ModelUnavailable:
            problems.append('document tags')
        else:
            if find_record(directory, name) != record:
                finish('failed', 'The file changed during analysis. Queue it again.')
                return True
            if not claimed.first():
                return True
            RecordAnalysis.query.filter_by(user_id=user_id, filename=name, modified=modified, size=size).update(
                {'tags': tags}, synchronize_session=False,
            )
            db.session.commit()
    try:
        vector = db.session.get(RecordVectors, (user_id, name))
        needs_vectors = not vector or not vector.matches(record)
        db.session.rollback()
        if needs_vectors:
            embeddings = []
            for start in range(0, len(chunks), 48):
                embeddings.extend(embed_texts([chunk['text'] for chunk in chunks[start:start + 48]]))
            vectors = np.array(embeddings, dtype='<f4')
            vectors /= np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-12)
            if find_record(directory, name) != record:
                finish('failed', 'The file changed during analysis. Queue it again.')
                return True
            if not claimed.first():
                db.session.rollback()
                return True
            db.session.merge(RecordVectors(user_id=user_id, filename=name, modified=modified, size=size,
                                           model=vector_recipe(), vectors=vectors.tobytes()))
            db.session.commit()
    except ModelUnavailable:
        problems.append('embeddings')
    if problems:
        message = f'Text search is ready. The local model could not generate {" or ".join(problems)}.'
        finish('retry' if attempts < 3 else 'failed', message, delay=120)
    else:
        if find_record(directory, name) != record:
            finish('failed', 'The file changed during analysis. Queue it again.')
        else:
            finish('ready')
    return True


@app.get('/dicom/slice/<path:filename>/<int:slice_index>')
@login_required
def serve_dicom_slice(filename, slice_index):
    from matplotlib.image import imsave
    from pydicom.pixels import apply_voi_lut

    record = find_record(account_directory('summary_dir'), filename)
    if not record or record.kind != 'DICOM':
        abort(404)
    try:
        dataset = pydicom.dcmread(record.path)
        pixels = apply_voi_lut(dataset.pixel_array, dataset)
        frame_count = int(dataset.get('NumberOfFrames', 1))
        if slice_index >= frame_count:
            abort(404)
        frame = pixels[slice_index] if frame_count > 1 else pixels
        scaled = np.interp(frame, (frame.min(), frame.max()), (0, 255)).astype(np.uint8)
        image = io.BytesIO()
        imsave(image, scaled, cmap='gray', format='png')
        image.seek(0)
    except (ValueError, OSError, RuntimeError):
        abort(422, 'This DICOM image could not be rendered. Download the original to open it in a DICOM viewer.')
    return send_file(image, mimetype='image/png')


@app.route('/upload', methods=['GET', 'POST'])
@login_required
def upload_file():
    error = None
    status = 400
    if request.method == 'POST':
        try:
            health_file = request.form.get('Type', 'HL_File') == 'HL_File'
            directory = account_directory('summary_dir' if health_file else 'folderpath')
            ocr = account_directory('ocr_files') if health_file else None
            files = [file for field in ('File', 'Directory') for file in request.files.getlist(field) if file.filename]
            reserved = () if health_file else ('summary', 'ocr_files', 'upload')
            names = store_uploads(files, directory, app.config['UPLOAD_SCANNER'], ocr, reserved_roots=reserved)
        except (ValueError, FileExistsError) as exc:
            error = str(exc)
        except ScannerUnavailable:
            error = 'The upload scanner is unavailable. Your file was not saved. Ask your server administrator to check ClamAV.'
            status = 503
        except OSError:
            error = 'The server could not save the file. Ask your server administrator to check available storage and permissions.'
            status = 503
        else:
            flash('File uploaded.' if len(names) == 1 else f'Uploaded {len(names)} files.')
            if health_file:
                queue_health_files(current_user.id, directory, names)
                db.session.commit()
            if health_file:
                target = url_for('display_file', filename=names[0]) if len(names) == 1 else url_for('dicom_files')
            else:
                target = url_for('folder_index')
            return redirect(target, code=303)
    return render_template('upload.html', active='records', error=error), status if error else 200


@app.route('/share', methods=['GET', 'POST'])
@login_required
def share():
    directory = account_directory('summary_dir')
    records = list_records(directory)
    names = request.form.getlist('files')
    notes = note_query().order_by(PersonalNote.date.desc()).all()
    note_ids = request.form.getlist('notes')
    selected_records = [record for record in records if record.name in names]
    selected_notes = [note for note in notes if str(note.id) in note_ids]
    error = None
    review = False
    local_download = False
    if request.method == 'POST':
        review = bool(selected_records or selected_notes) and len(selected_records) == len(set(names)) and len(selected_notes) == len(set(note_ids))
        if request.form.get('action') == 'change':
            review = False
        elif not review:
            error = 'Choose records that are still available and review them again.'
        elif request.form.get('action') in {'create', 'download'}:
            signature = share_signature(selected_records, selected_notes)
            password = request.form.get('archive_password', '')
            local_download = request.form.get('action') == 'download'
            if not hmac.compare_digest(request.form.get('review', '').encode(), signature.encode()):
                error = 'A selected record changed. Review the current selection before sharing.'
            elif not password.strip() or len(password.encode()) > 128:
                error = 'Enter a ZIP password of up to 128 bytes.'
            else:
                try:
                    return create_share(selected_records, selected_notes, password, local_download=local_download)
                except ShareUnavailable as issue:
                    local_download = True
                    error = str(issue)
                except ValueError as issue:
                    error = str(issue)
                except OSError:
                    error = 'The archive could not be created. Try again with fewer records.'
    signature = share_signature(selected_records, selected_notes) if review else None
    return render_template('share.html', active='records', records=records, notes=notes, selected_records=selected_records,
                           selected_notes=selected_notes, signature=signature, error=error,
                           local_download=local_download), 400 if error else 200


def share_signature(records, notes):
    selection = [(record.name, record.size, record.modified) for record in records]
    selection.extend((note.id, note.title, note.body, note.recorded_at) for note in notes)
    return hmac.digest(csrf_token().encode(), json.dumps(selection).encode(), 'sha256').hex()


def create_share(records, notes, password, *, local_download=False):
    if sum(record.size for record in records) > 50 * 1024 * 1024:
        raise ValueError('Choose up to 50 MB of files for one share.')
    tagged = []
    for record in records:
        analysis = db.session.get(RecordAnalysis, (current_user.id, record.name))
        tagged.append(replace(record, tags=tuple(analysis.tags)) if analysis and analysis.matches(record) else record)
    directory = Path(tempfile.mkdtemp(prefix='darnahi-share-'))
    try:
        archive = directory / ARCHIVE_NAME
        build_archive(archive, password, tagged, notes)
        if local_download:
            stream = archive.open('rb')
            try:
                response = send_file(stream, as_attachment=True, download_name=ARCHIVE_NAME,
                                     mimetype='application/zip')
                response.content_length = os.fstat(stream.fileno()).st_size
                return response
            except BaseException:
                stream.close()
                raise
            finally:
                shutil.rmtree(directory, ignore_errors=True)
        link = start_share(directory)
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise
    from base64 import b64encode

    image = io.BytesIO()
    qrcode.make(link).save(image)
    return render_template('share_ready.html', active='records', link=link, minutes=SHARE_MINUTES,
                           qr=b64encode(image.getvalue()).decode())


@app.post('/zip_summary')
@login_required
def zip_summary():
    return redirect(url_for('share'), code=303)


def update_chart_answers(nodes, form, prefix=''):
    for index, node in enumerate(nodes):
        key = f'{prefix}{index}'
        if children := node.get('items'):
            update_chart_answers(children, form, f'{key}-')
            continue
        kind = node.get('dataType')
        value = form.get(key)
        if value is None or kind not in {'ST', 'TX', 'DT', 'CWE'}:
            continue
        if kind == 'CWE' and value:
            answers = chart_choices(node)
            if answers:
                if value == 'existing':
                    continue
                if not value.isdecimal() or int(value) >= len(answers):
                    raise ValueError('Choose an available answer.')
                value = answers[int(value)]
            elif len(value.strip()) <= 250:
                value = {'text': value.strip()} if value.strip() else ''
            else:
                raise ValueError('Enter an answer of up to 250 characters.')
        if kind == 'DT' and value:
            value = date.fromisoformat(value).isoformat()
        if value:
            node['value'] = value
        else:
            node.pop('value', None)
            node.pop('valueOther', None)


def chart_choices(node):
    answers = node.get('answers') or []
    if node.get('questionCode') == 'allergy_name' and not any(
        choice.get('text', '').strip().casefold() in {'none', 'no known allergies'} for choice in answers
    ):
        return [{'text': 'No known allergies'}, *answers]
    return answers


def add_medication_row(nodes, raw_index):
    if not raw_index.isdecimal() or int(raw_index) >= len(nodes):
        raise ValueError('Choose a medication section.')
    index = int(raw_index)
    node = nodes[index]
    if node.get('linkId') != '/medications' or node.get('questionCardinality', {}).get('max') != '*':
        raise ValueError('Choose a medication section.')
    duplicate = deepcopy(node)
    pending = [duplicate]
    while pending:
        item = pending.pop()
        for key in ('value', 'valueOther'):
            item.pop(key, None)
        pending.extend(item.get('items', []))
    nodes.insert(index + 1, duplicate)


def remove_medication_row(nodes, raw_index):
    if (not raw_index.isdecimal() or int(raw_index) >= len(nodes) or
            nodes[int(raw_index)].get('linkId') != '/medications'):
        raise ValueError('Choose a medication to remove.')
    del nodes[int(raw_index)]


def write_chart(directory, data):
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', dir=directory, prefix='.chart-', delete=False) as temporary:
        path = Path(temporary.name)
        try:
            json.dump(data, temporary, indent=4)
            temporary.flush()
            path.replace(directory / 'chart.json')
        finally:
            path.unlink(missing_ok=True)


CHART_HISTORY = {
    'past': 'Past medical history',
    'surgical': 'Surgical history',
    'other': 'Other history',
    'immunization': 'Immunization history',
}
ATTACHMENT_TYPES = {'.pdf', '.png', '.jpg', '.jpeg', '.gif', '.webp', '.tif', '.tiff'}


def ensure_chart_demographics(nodes, fallback):
    fields = demographic_fields(nodes)
    missing = []
    if 'date of birth' not in fields:
        node = {'question': 'Date of birth', 'dataType': 'DT'}
        if fallback:
            node['value'] = fallback.birth.isoformat()
        missing.append(node)
    if 'biological sex' not in fields:
        choices = [{'text': value} for value in ('Female', 'Male', 'Other')]
        node = {'question': 'Biological sex', 'dataType': 'CWE', 'answers': choices}
        if fallback:
            if value := next((item for item in choices if item['text'].casefold() == fallback.sex), None):
                node['value'] = value
        missing.append(node)
    if missing:
        nodes.append({'question': 'About me', 'linkId': '/demographics', 'dataType': 'SECTION', 'items': missing})


def health_attachments(files, directory, mirror):
    if any(Path(file.filename).suffix.casefold() not in ATTACHMENT_TYPES for file in files):
        raise ValueError('Choose a PDF or an image for the attachment.')
    return store_uploads(files, directory, app.config['UPLOAD_SCANNER'], mirror) if files else []


def queue_health_files(user_id, directory, names):
    for name in names:
        record = find_record(directory, name)
        if record and record.path.suffix.casefold() in SUPPORTED_TYPES:
            enqueue_analysis(user_id, record)


@contextmanager
def chart_lock(directory):
    import fcntl

    directory.mkdir(parents=True, exist_ok=True)
    with (directory / '.chart.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def unlink_chart_attachment(directory, name):
    """Drop a deleted file from the attachments listed in Chartit."""
    path = directory / 'chart.json'
    if not path.is_file():
        return
    with chart_lock(directory):
        try:
            data = json.loads(path.read_bytes())
        except ValueError:
            return  # An unreadable chart must not stop a file from being deleted.
        history = data.get('darnahiHistory') if isinstance(data, dict) else None
        changed = False
        for section in history.values() if isinstance(history, dict) else ():
            if name in (section.get('attachments') or ()):
                section['attachments'] = [item for item in section['attachments'] if item != name]
                changed = True
        if changed:
            write_chart(directory, data)


@app.route('/chart', methods=['GET', 'POST'])
@login_required
def chart():
    directory = account_directory('summary_dir')
    path = account_entry(directory, 'chart.json')
    editing = request.method == 'POST' or request.args.get('edit') == '1'
    try:
        contents = path.read_bytes() if path.is_file() else b''
        data = json.loads(contents) if contents else {'name': 'Chartit', 'items': []}
        if not isinstance(data, dict) or not isinstance(data.get('items'), list):
            raise ValueError
        ensure_chart_demographics(data['items'], db.session.get(WellnessProfile, current_user.id))
        history = data.setdefault('darnahiHistory', {})
        if not isinstance(history, dict):
            raise ValueError
        revision = hashlib.sha256(contents).hexdigest()
    except (OSError, ValueError):
        return render_template('chart.html', active='home', error='The chart could not be opened. Ask your server administrator to check the file.'), 422

    row = request.form.get('add_medication')
    removed, detached = request.form.get('remove_medication'), request.form.get('remove_attachment')
    error, status = None, 200
    if request.method == 'POST':
        published = []
        mirror = account_directory('ocr_files')
        try:
            with chart_lock(directory):
                current = path.read_bytes() if path.is_file() else b''
                if request.form.get('chart_revision') != revision or current != contents:
                    error, status = 'The chart changed while you were editing. Review the current values and make your changes again.', 409
                else:
                    update_chart_answers(data['items'], request.form)
                    birth = demographic_fields(data['items']).get('date of birth', {}).get('value')
                    if birth and not date(1900, 1, 1) <= date.fromisoformat(birth) <= date.today():
                        raise ValueError('Enter a date of birth from 1900 through today.')
                    if row == 'new' and not any(node.get('linkId') == '/medications' for node in data['items']):
                        data['items'].append({
                            'dataType': 'SECTION', 'linkId': '/medications', 'question': 'Medications',
                            'questionCardinality': {'max': '*'},
                            'items': [{'dataType': 'ST', 'questionCode': code, 'question': label}
                                      for code, label in [('med_name', 'Medication'), ('med_strength', 'Strength'),
                                                          ('med_instructions', 'Instructions'), ('med_resupply', 'Resupply')]],
                        })
                    elif row:
                        add_medication_row(data['items'], row)
                    if removed is not None:
                        remove_medication_row(data['items'], removed)
                    for key in CHART_HISTORY:
                        text = request.form.get(f'history_{key}', '').strip()
                        if len(text) > 5000:
                            raise ValueError('Keep each history section under 5,000 characters.')
                        section = history.setdefault(key, {'text': '', 'attachments': []})
                        section['text'] = text
                        files = [file for file in request.files.getlist(f'attachment_{key}') if file.filename]
                        names = health_attachments(files, directory, mirror)
                        published.extend(names)
                        section['attachments'] = [name for name in dict.fromkeys([*section['attachments'], *names])
                                                  if detached != f'{key}:{name}']
                    write_chart(directory, data)
        except ScannerUnavailable:
            error, status = 'The upload scanner is unavailable. Your chart was not saved.', 503
        except (OSError, ValueError) as issue:
            error, status = (str(issue) if isinstance(issue, ValueError) else 'The chart could not be saved.'), 400
        if error:
            for name in published:
                for root in (directory, mirror):
                    (root / name).unlink(missing_ok=True)
        else:
            queue_health_files(current_user.id, directory, published)
            db.session.commit()
            flash('Medication row added. Enter the details and save the chart.' if row else
                  'Medication removed. Your other changes were saved.' if removed is not None else
                  'Attachment removed from Chartit. The file is still in Records.' if detached else 'Chart saved.')
            if detached:
                return redirect(url_for('chart', edit=1, _anchor='history-' + detached.partition(':')[0]), code=303)
            return redirect(url_for('chart', edit=1, _anchor='chart-medications') if row or removed is not None
                            else url_for('chart'), code=303)
    return render_template('chart.html', active='home', chart_data=data, chart_revision=revision,
                           chart_choices=chart_choices, history_labels=CHART_HISTORY, history=history,
                           editing=editing, error=error), status


@app.post('/save-edits')
@login_required
def save_edits():
    data = request.get_json()
    if not isinstance(data, dict) or not isinstance(data.get('items'), list):
        return jsonify(status='error', message='Choose a valid chart.'), 400
    directory = account_directory('summary_dir')
    write_chart(directory, data)
    return jsonify(status='success', message='Chart saved.')


@app.get('/custom_static/<filename>')
@login_required
def custom_static(filename):
    if filename != 'chart.json':
        abort(404)
    path = account_entry(account_directory('summary_dir'), filename)
    if not path.is_file():
        abort(404)
    return send_file(path, mimetype='application/json')


# Every table with a user_id is either in the backup or named in BACKUP_SKIPS.
BACKUP_TABLES = {
    'measurement': 'Weight, blood pressure and glucose', 'measurement_setting': 'Measurement settings',
    'glucose_profile': 'Glucose settings', 'ibs_entry': 'IBS', 'anxiety_entry': 'Anxiety distress ratings',
    'gad7_result': 'Anxiety GAD-7', 'strep_check': 'Strep checks', 'strep_log': 'Sore-throat diary',
    'immunization': 'Immunizations and wellness', 'wellness_profile': 'Wellness profile',
    'apple_health_metric': 'Apple Health measures', 'apple_health_day': 'Apple Health by day',
    'apple_health_sleep': 'Apple Health sleep', 'apple_health_workout': 'Apple Health workouts',
    'fitbit_metric': 'Fitbit measures', 'fitbit_day': 'Fitbit by day', 'fitbit_intraday': 'Fitbit through the day',
    'fitbit_sleep': 'Fitbit sleep', 'fitbit_exercise': 'Fitbit exercise',
}
BACKUP_SKIPS = {'account_login', 'assistant_turn', 'assistant_memory', 'record_analysis', 'record_vectors', 'analysis_job',
                'personal_note', 'specialty_access', 'enabled_module', 'ollama_preference', 'codex_preference',
                'apple_health_import', 'fitbit_import'}


def backup_tables(user_id):
    for name, title in BACKUP_TABLES.items():
        table = db.metadata.tables[name]
        columns = [column for column in table.columns if column.name not in {'id', 'user_id'}]
        query = db.select(*columns).where(table.c.user_id == user_id)
        if name == 'immunization':
            detail = WellnessEntryDetail.__table__
            columns += [detail.c.kind, detail.c.recommendation]
            query = db.select(*columns).select_from(table.outerjoin(detail, detail.c.entry_id == table.c.id)).where(
                table.c.user_id == user_id)
        yield title, [column.name for column in columns], [tuple(row) for row in db.session.execute(query)]


@app.post('/settings/backup')
@login_required
def download_backup():
    password = request.form.get('backup_password', '')
    if password != request.form.get('backup_password_again', '') or len(password.encode()) > 128:
        flash('The two backup passwords do not match. Enter the same one twice, up to 128 bytes, or leave both empty.')
        return redirect(url_for('settings'), code=303)
    folder = account_directory()
    needed = sum(path.stat().st_size for path, _ in account_files(folder)) + 50 * 1024 * 1024
    if needed > shutil.disk_usage(app.instance_path).free:
        flash('This server does not have enough free space to prepare the backup.')
        return redirect(url_for('settings'), code=303)
    notes = [(note.id, note.title, note.recorded_at, NOTE_CATEGORIES.get(category, 'General'), note.body)
             for note, category in db.session.query(PersonalNote, PersonalNoteCategory.category).outerjoin(
                 PersonalNoteCategory, PersonalNoteCategory.note_id == PersonalNote.id).filter(
                 PersonalNote.user_id == current_user.id).order_by(PersonalNote.date)]
    # The temporary file has no name on disk and disappears when the download ends.
    stream = tempfile.TemporaryFile(dir=app.instance_path)
    try:
        write_backup(stream, folder, notes, backup_tables(current_user.id), password)
        size = stream.tell()
        stream.seek(0)
        response = send_file(stream, as_attachment=True, mimetype='application/zip',
                             download_name=f'darnahi-backup-{date.today().isoformat()}.zip')
        response.content_length = size
        return response
    except OSError:
        stream.close()
        flash('The backup could not be prepared. Ask your server administrator to check storage and permissions.')
        return redirect(url_for('settings'), code=303)


# Values the pages look up by name. A CSV edited by hand must not be able to break a page.
RESTORE_CHECKS = {
    'measurement': lambda row: row['kind'] in measurements.KINDS and (row['kind'] != 'bp' or row['value2'] is not None) and (
        row['context'] is None or row['context'] in measurements.GLUCOSE_CONTEXTS),
    'measurement_setting': lambda row: row['weight_unit'] in ('kg', 'lb'),
    'ibs_entry': lambda row: (row['kind'] == 'food' and row['meal'] in ibs.MEALS and row['food']) or (
        row['kind'] == 'symptom' and (row['bristol'] is None or row['bristol'] in ibs.BRISTOL)),
    'anxiety_entry': lambda row: row['suds'] in anxiety.SUDS_LEVELS and (
        row['suds_after'] is None or row['suds_after'] in anxiety.SUDS_LEVELS),
    'gad7_result': lambda row: re.fullmatch('[0-3]{7}', row['answers']) and row['score'] == sum(map(int, row['answers'])),
    'strep_check': lambda row: row['age'] in strep.AGES,
    'strep_log': lambda row: row['test'] in strep.TESTS and row['temp_unit'] in ('C', 'F'),
    'immunization': lambda row: row['vaccine'],
}


def restored_value(column, text):
    """Turn CSV text back into the column's own type."""
    if text == '' and column.nullable:
        return None
    kind = column.type
    if isinstance(kind, db.Boolean):
        return {'True': True, 'False': False}[text]
    if isinstance(kind, db.Integer):
        return int(text)
    if isinstance(kind, db.Float):
        if not np.isfinite(value := float(text)):
            raise ValueError
        return value
    if isinstance(kind, db.DateTime):
        return datetime.fromisoformat(text)
    if isinstance(kind, db.Date):
        return date.fromisoformat(text)
    if getattr(kind, 'length', None) and len(text) > kind.length:
        raise ValueError
    return text


def read_restored_tables(backup):
    """{table name: [row, ...]} with every value checked, before anything is saved."""
    tables = {}
    for name, title in BACKUP_TABLES.items():
        columns = [column for column in db.metadata.tables[name].columns if column.name not in {'id', 'user_id'}]
        rows = []
        for number, text in enumerate(backup.table(title), 2):
            try:
                row = {column.name: restored_value(column, text[column.name]) for column in columns}
                if not RESTORE_CHECKS.get(name, lambda row: True)(row):
                    raise ValueError
            except (KeyError, TypeError, ValueError, OverflowError):
                raise RestoreError(f'Row {number} of “{title}.csv” was changed and cannot be read. Nothing was restored.') from None
            if name == 'immunization':
                kind, key = text.get('kind') or '', text.get('recommendation') or ''
                row['detail'] = (kind, key if key in RECOMMENDATIONS else None) if kind in {'immunization', 'wellness'} else None
            rows.append(row)
        tables[name] = rows
    return tables


def restore_tables(user_id, tables):
    """Add rows that are not here yet. Returns (added, already here, device imports left alone)."""
    added = same = 0
    kept = []
    for module, names in MODULE_TABLES.items():
        if not any(tables[name] for name in names):
            continue
        if module in (APPLE_HEALTH, FITBIT):
            # Daily totals from two imports cannot be mixed, so an existing import stays as it is.
            importing = db.session.get(AppleHealthImport if module == APPLE_HEALTH else FitbitImport, user_id)
            if (importing and importing.state in ('queued', 'running')) or any(db.session.execute(
                    db.select(db.metadata.tables[name].c.user_id).where(db.metadata.tables[name].c.user_id == user_id).limit(1)
            ).first() for name in names):
                kept.append(MODULES[module][0])
                continue
        for name in names:
            table = db.metadata.tables[name]
            columns = [column for column in table.columns if column.name not in {'id', 'user_id'}]
            own_key = [column.name for column in table.primary_key if column.name != 'user_id']
            # A Wellness entry loses its attachment when that file is deleted, but it is still the same entry.
            compared = [column.name for column in columns if column.name != 'attachment'] if own_key == ['id'] else own_key
            here = {tuple(row) for row in db.session.execute(
                db.select(*(table.c[key] for key in compared)).where(table.c.user_id == user_id))} if compared else set(
                db.session.execute(db.select(table.c.user_id).where(table.c.user_id == user_id)).scalars())
            fresh = []
            for row in tables[name]:
                key = tuple(row[column] for column in compared) if compared else user_id
                if key in here:
                    same += 1
                    continue
                here.add(key)
                detail = row.pop('detail', None)
                if name == 'immunization':
                    saved = Immunization(user_id=user_id, **row)
                    db.session.add(saved)
                    db.session.flush()
                    if detail:
                        db.session.add(WellnessEntryDetail(entry_id=saved.id, kind=detail[0], recommendation=detail[1]))
                    added += 1
                else:
                    fresh.append({'user_id': user_id, **row})
            for start in range(0, len(fresh), 5000):
                db.session.execute(table.insert(), fresh[start:start + 5000])
            added += len(fresh)
        db.session.execute(insert(EnabledModule).values(user_id=user_id, module=module).on_conflict_do_nothing())
    if tables['wellness_profile'] and not db.session.get(WellnessProfile, user_id):
        db.session.add(WellnessProfile(user_id=user_id, **tables['wellness_profile'][0]))
    return added, same, kept


def restore_notes(user_id, notes):
    names = {title: key for key, title in NOTE_CATEGORIES.items()}
    here = {(note.title, note.recorded_at, note.body) for note in PersonalNote.query.filter_by(user_id=user_id)}
    added = 0
    for title, day, clock, category, body in notes:
        recorded = day.isoformat() + (f'T{clock:%H:%M}' if clock else '')
        if (title, recorded, body) in here:
            continue
        here.add((title, recorded, body))
        note = PersonalNote(user_id=user_id, title=title, body=body, date=day)
        db.session.add(note)
        db.session.flush()
        db.session.add(PersonalNoteCategory(note_id=note.id, category=names.get(category, 'general')))
        if clock:
            db.session.add(PersonalNoteTime(note_id=note.id, clock=clock))
        added += 1
    return added, len(notes) - added


def restore_backup(backup, *, replace_chart=False):
    """Add everything in a backup that this account does not have. Existing files and entries are never changed."""
    folder, summary, mirror = account_directory(), account_directory('summary_dir'), account_directory('ocr_files')
    if backup.size * 2 + 100 * 1024 * 1024 > shutil.disk_usage(app.config['RECORD_ROOT']).free:
        raise RestoreError('This server does not have enough free space to restore the backup.')
    # Read and check everything first, so a damaged backup changes nothing.
    chart, notes, tables = backup.chart(), list(backup.notes()), read_restored_tables(backup)
    result = {'files': 0, 'same': 0, 'different': [], 'refused': [], 'chart': None}
    published, records = [], []
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder, prefix='.restore-') as workspace, chart_lock(summary):
        staged = []
        for name, root, relative, saved in backup.files():
            if relative == 'medical_records.db':
                continue  # An index kept by older versions; Darnahi rebuilds what it needs.
            try:
                target = record_path(summary if root else folder, relative)
                if not root and (relative.split('/')[0].casefold() == 'summary' or '/' not in relative and
                                 (folder / relative).is_dir()):
                    raise ValueError
            except ValueError:
                result['refused'].append(relative)
                continue
            copy = Path(workspace) / str(len(staged))
            with open(copy, 'xb', opener=lambda path, flags: os.open(path, flags, 0o600)) as output:
                for block in backup.blocks(name):
                    output.write(block)
            if target.is_file():
                if filecmp.cmp(target, copy, shallow=False):
                    result['same'] += 1
                else:
                    result['different'].append(relative)
                copy.unlink()
                continue
            if target.exists() or any(parent.is_file() for parent in target.parents):
                result['refused'].append(relative)
                copy.unlink()
                continue
            os.utime(copy, (saved, saved))
            staged.append((copy, target, relative if root else None))
        for start in range(0, len(staged), 400):
            group = [copy for copy, _, _ in staged[start:start + 400]]
            scan_uploads(app.config['UPLOAD_SCANNER'], group,
                         timeout=120 + sum(path.stat().st_size for path in group) // 2_000_000)
        chart_path = summary / 'chart.json'
        previous = chart_path.read_bytes() if chart_path.is_file() else None
        try:
            for copy, target, record in staged:
                targets = [target]
                if record is not None and not (second := mirror / record).exists():
                    targets.append(second)
                for place in targets:
                    place.parent.mkdir(parents=True, exist_ok=True)
                    os.link(copy, place)
                    published.append(place)
                if record is not None:
                    records.append(record)
            result['files'] = len(staged)
            result['notes'], notes_here = restore_notes(current_user.id, notes)
            result['entries'], entries_here, result['kept'] = restore_tables(current_user.id, tables)
            result['same'] += notes_here + entries_here
            if chart is not None:
                try:
                    unchanged = previous is not None and json.loads(previous) == chart
                except ValueError:
                    unchanged = False
                if previous is None or (replace_chart and not unchanged):
                    if previous is not None:
                        keep = folder / f'chart-before-restore-{datetime.now():%Y-%m-%d-%H%M%S}.json'
                        keep.write_bytes(previous)
                        published.append(keep)
                    write_chart(summary, chart)
                    result['chart'] = 'restored'
                elif not unchanged:
                    result['chart'] = 'kept'
            queue_health_files(current_user.id, summary, records)
            db.session.commit()
        except BaseException:
            db.session.rollback()
            for place in reversed(published):
                place.unlink(missing_ok=True)
            if result['chart'] == 'restored':
                chart_path.unlink(missing_ok=True) if previous is None else chart_path.write_bytes(previous)
            raise
    return result


def restore_message(result):
    def count(number, word):
        return f'{number:,} {word}' if number == 1 else f'{number:,} {word[:-1] + "ies" if word.endswith("y") else word + "s"}'

    def names(items):
        return ', '.join(item if len(item) <= 60 else '…' + item[-59:] for item in items[:3]) + (f' and {len(items) - 3} more' if len(items) > 3 else '')
    parts = [count(number, word) for number, word in (
        (result['files'], 'file'), (result['notes'], 'note'), (result['entries'], 'tracker entry')) if number]
    if result['chart'] == 'restored':
        parts.append('Chartit')
    lines = [f'Restored: {", ".join(parts)}.' if parts else 'Nothing new to restore.']
    if result['same']:
        lines.append(f'{result["same"]:,} already here.')
    if result['chart'] == 'kept':
        lines.append('Your current Chartit was kept. To use the one in the backup, restore again and tick “Replace my current Chartit”.')
    if result['different']:
        lines.append(f'You already have a different file with the same name, so yours was kept: {names(result["different"])}.')
    if result['kept']:
        lines.append(f'Your current {" and ".join(result["kept"])} data was kept.')
    if result['refused']:
        lines.append(f'Could not be restored: {names(result["refused"])}.')
    if result['files']:
        lines.append('Darnahi is reading the restored records now.')
    return ' '.join(lines)


@app.post('/settings/restore')
@login_required
def restore_from_backup():
    import fcntl

    upload = request.files.get('backup')
    back = redirect(url_for('settings'), code=303)
    if not upload or not upload.filename:
        flash('Choose a backup ZIP to restore.')
        return back
    folder = account_directory()
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / '.restore.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            flash('A restore is already running. Wait for it to finish.')
            return back
        try:
            result = restore_backup(Backup(upload.stream, request.form.get('restore_password', '')),
                                    replace_chart=request.form.get('replace_chart') == '1')
        except RestoreError as issue:
            flash(str(issue))
        except ValueError:
            flash('A file in this backup did not pass the malware check. Nothing was restored.')
        except ScannerUnavailable:
            flash('The upload scanner is unavailable, so nothing was restored. Ask your server administrator to check ClamAV.')
        except (OSError, SQLAlchemyError):
            app.logger.exception('Restore failed')
            flash('The backup could not be restored, and nothing was changed. Ask your server administrator to check storage.')
        else:
            flash(restore_message(result))
    return back


@app.get('/connect_nc')
@login_required
def connect_nc():
    return redirect(url_for('settings'))


@app.get('/settings/connection-qr')
@app.get('/connect/qr')
def connection_qr():
    image = io.BytesIO()
    address = connection_address()
    if address is None:
        abort(503, 'No LAN address is available. Connect this server to the network.')
    host = f'[{address}]' if address.version == 6 else str(address)
    scheme = 'https' if app.config['SESSION_COOKIE_SECURE'] else 'http'
    qrcode.make(f'{scheme}://{host}:3001{url_for("login")}').save(image)
    image.seek(0)
    return send_file(image, mimetype='image/png')


def connection_address():
    def usable(value):
        try:
            address = ipaddress.ip_address(value)
        except ValueError:
            return None
        return address if not (address.is_loopback or address.is_unspecified or
                               address.is_multicast or address.is_link_local) else None

    for setting in ('DARNAHI_LAN_IP', 'DARNAHI_BIND'):
        if address := usable(os.environ.get(setting, '')):
            return address
    peer = usable(request.remote_addr or '')
    # A UDP connect looks up the outgoing interface without sending a packet.
    routes = [peer, ipaddress.ip_address('192.0.2.1')]
    for destination in filter(None, routes):
        family = socket.AF_INET6 if destination.version == 6 else socket.AF_INET
        try:
            with socket.socket(family, socket.SOCK_DGRAM) as route:
                route.connect((str(destination), 9))
                if address := usable(route.getsockname()[0]):
                    return address
        except OSError:
            continue
    return None


@app.route('/register', methods=['GET', 'POST'])
@login_required
def register():
    error = None
    username = current_user.login_name
    if request.method == 'POST':
        current = request.form.get('current_password', '')
        new = request.form.get('password', '')
        username = request.form.get('username', username).strip()
        if not 0 < len(current.encode()) <= 72 or not bcrypt.check_password_hash(current_user.password, current):
            error = 'Enter your current password.'
        elif username != current_user.login_name and not valid_username(username):
            error = 'Use 3 to 32 letters, numbers, hyphens, or underscores for the username.'
        elif new and (len(new) < 12 or len(new.encode()) > 72):
            error = 'Use at least 12 characters and at most 72 bytes.'
        elif not new and username == current_user.login_name:
            error = 'Enter a new username or password.'
        else:
            if username_taken(username, current_user.id):
                error = 'This username is already in use.'
            else:
                if username != current_user.login_name:
                    db.session.merge(AccountLogin(user_id=current_user.id, name=username,
                                                  revision=secrets.token_urlsafe(24)))
                if new:
                    current_user.password = bcrypt.generate_password_hash(new).decode()
                try:
                    db.session.commit()
                except IntegrityError:
                    db.session.rollback()
                    error = 'This username is already in use.'
                else:
                    logout_user()
                    session.clear()
                    flash('Account updated. Sign in again.')
                    return redirect(url_for('login'), code=303)
    return render_template('register.html', active='settings', error=error, username=username), 400 if error else 200


@app.get('/pabv')
@login_required
def pabv():
    return render_template('pabv.html', active='home')


MODULES = {
    'Immunization_Tracker': ('Wellness tracker', 'Track immunizations, preventive care, and reports.'),
    'Weight_Tracker': ('Measurement tracker', 'Log weight, glucose, or blood pressure.'),
    'Ibs_Module': ('IBS tracker', 'Keep track of meals, symptoms, and patterns.'),
    'Anxiety_Module': ('Anxiety module', 'Track distress (SUDS), check in with GAD-7, and learn CBT tools.'),
    'Strep_Module': ('Strep throat', 'Check the chance of strep, keep a sore-throat diary, and learn the warning signs.'),
    'Applehealth': ('🍎 Apple Health', 'Import your iPhone Health export and see steps, heart, sleep, and workouts.'),
    'Fitbit': ('⌚ Fitbit', 'Import your Fitbit data from Google Takeout and see heatmaps of steps, sleep, and heart rate.'),
}


IMMUNIZATION = 'Immunization_Tracker'
MEASUREMENTS = 'Weight_Tracker'
IBS = 'Ibs_Module'
ANXIETY = 'Anxiety_Module'
STREP = 'Strep_Module'
APPLE_HEALTH = 'Applehealth'
FITBIT = 'Fitbit'
# Modules built into Darnahi: enabled per account, with their data kept in that account.
NATIVE_MODULES = {IMMUNIZATION: 'immunization_tracker', MEASUREMENTS: 'measurement_tracker', IBS: 'ibs_tracker',
                  ANXIETY: 'anxiety_tracker', STREP: 'strep_tracker',
                  APPLE_HEALTH: 'applehealth_tracker', FITBIT: 'fitbit_tracker'}
# The backup tables each module owns.
MODULE_TABLES = {
    MEASUREMENTS: ('measurement', 'measurement_setting', 'glucose_profile'), IBS: ('ibs_entry',),
    ANXIETY: ('anxiety_entry', 'gad7_result'), STREP: ('strep_check', 'strep_log'),
    IMMUNIZATION: ('immunization',), APPLE_HEALTH: tuple(name for name in BACKUP_TABLES if name.startswith('apple_health')),
    FITBIT: tuple(name for name in BACKUP_TABLES if name.startswith('fitbit')),
}


def module_enabled(module):
    return db.session.get(EnabledModule, (current_user.id, module)) is not None


def immunization_enabled():
    return module_enabled(IMMUNIZATION)


def measurement_form_values(kind, unit):
    now = datetime.now().replace(second=0, microsecond=0)
    return {'kind': kind, 'taken': now.isoformat(timespec='minutes'), 'value': '', 'value2': '',
            'unit': unit if kind == 'weight' else 'mg/dL', 'context': 'fasting'}


def parse_measurement(form, kind):
    """Validate one reading; returns (taken, value, value2, context) in stored units."""
    try:
        taken = datetime.fromisoformat(form.get('taken', '').strip())
    except ValueError:
        raise ValueError('Enter the date and time of the reading.') from None
    if taken > datetime.now() + timedelta(days=1) or taken.year < 1900:
        raise ValueError('Enter a date and time that is not in the future.')
    try:
        value = float(form.get('value', ''))
        value2 = float(form['value2']) if kind == 'bp' else None
    except (KeyError, ValueError):
        raise ValueError('Enter the reading as a number.') from None
    context = None
    if kind == 'weight':
        unit = form.get('unit', 'kg')
        if unit not in ('kg', 'lb'):
            raise ValueError('Choose kg or lb.')
        value = value * measurements.KG_PER_LB if unit == 'lb' else value
        low, high = measurements.LIMITS['weight']
        if not low <= value <= high:
            raise ValueError('Enter a weight between 20 and 400 kg (44 and 880 lb).')
    elif kind == 'bp':
        (s_low, s_high), (d_low, d_high) = measurements.LIMITS['systolic'], measurements.LIMITS['diastolic']
        if not (s_low <= value <= s_high and d_low <= value2 <= d_high and value2 < value):
            raise ValueError('Enter systolic (top number, 60–260) above diastolic (bottom number, 30–160).')
    else:
        if form.get('unit') == 'mmol/L':
            value *= measurements.MGDL_PER_MMOL
        context = form.get('context', 'random')
        if context not in measurements.GLUCOSE_CONTEXTS:
            raise ValueError('Choose when the reading was taken.')
        low, high = measurements.LIMITS['glucose']
        if not low <= value <= high:
            raise ValueError('Enter glucose between 20 and 600 mg/dL (1.1 and 33.3 mmol/L).')
    return taken, round(value, 2), value2, context


@app.route('/modules/measurements', methods=['GET', 'POST'])
@login_required
def measurement_tracker():
    if not module_enabled(MEASUREMENTS):
        return redirect(url_for('install', app_name_file=MEASUREMENTS))
    kind = request.values.get('kind', 'weight')
    period = request.values.get('range', '90d')
    if kind not in measurements.KINDS or period not in measurements.RANGES:
        abort(404)
    setting = db.session.get(MeasurementSetting, current_user.id) or MeasurementSetting(user_id=current_user.id, weight_unit='kg')
    values = measurement_form_values(kind, setting.weight_unit)
    error, status = None, 200
    coach = {'days': [], 'minutes': 30, 'note': '', 'question': '', 'reply': None, 'offline': False}
    if request.method == 'POST':
        action = request.form.get('action')
        back = redirect(url_for('measurement_tracker', kind=kind, range=period), code=303)
        if action == 'disable':
            db.session.delete(db.session.get(EnabledModule, (current_user.id, MEASUREMENTS)))
            db.session.commit()
            flash('Measurement tracker removed from Home. Your readings are saved.')
            return redirect(url_for('home'), code=303)
        if action == 'delete':
            reading = Measurement.query.filter_by(id=request.form.get('id', type=int), user_id=current_user.id).first_or_404()
            db.session.delete(reading)
            db.session.commit()
            flash('Reading deleted.')
            return back
        if action == 'exercise' and kind == 'weight':
            coach['days'] = [day for day in measurements.WEEKDAYS if day in request.form.getlist('days')]
            coach['minutes'] = request.form.get('minutes', type=int)
            coach['note'] = request.form.get('note', '').strip()[:300]
            if not coach['days'] or coach['minutes'] not in measurements.EXERCISE_MINUTES:
                error, status = 'Choose at least one day and how many minutes you have.', 400
            else:
                try:
                    plan, aerobic = measurements.exercise_skeleton(coach['days'], coach['minutes'])
                    coach['reply'] = plan_exercise(plan, coach['note'])
                    tip = measurements.shortfall_tip(coach['days'], coach['minutes'], aerobic)
                    coach['reply'] += f'\n\n{tip}' if tip else ''
                except ModelUnavailable:
                    coach['reply'] = measurements.exercise_fallback(coach['days'], coach['minutes'])
                    coach['offline'] = True
        elif action == 'glycemic' and kind == 'glucose':
            coach['question'] = request.form.get('question', '').strip()[:300]
            if not coach['question']:
                error, status = 'Type a food or a question about one.', 400
            else:
                foods = measurements.match_foods(coach['question'])
                try:
                    coach['reply'] = explain_glycemic(coach['question'], foods)
                except ModelUnavailable:
                    coach['reply'] = measurements.glycemic_fallback(foods)
                    coach['offline'] = True
        elif action == 'diabetes':
            db.session.merge(GlucoseProfile(user_id=current_user.id, diabetic=request.form.get('diabetic') == '1'))
            db.session.commit()
            flash('Glucose target range updated.')
            return back
        elif action == 'height':
            try:
                height = float(request.form.get('height', ''))
                height = height * 2.54 if request.form.get('height_unit') == 'in' else height
                if not 50 <= height <= 250:
                    raise ValueError
            except ValueError:
                error, status = 'Enter a height between 50 and 250 cm (20 and 98 in).', 400
            else:
                setting.height_cm = round(height, 1)
                db.session.merge(setting)
                db.session.commit()
                flash('Height saved.')
                return back
        elif action == 'add':
            values.update({key: request.form.get(key, values[key]).strip() for key in ('taken', 'value', 'value2', 'unit', 'context')})
            try:
                taken, value, value2, context = parse_measurement(request.form, kind)
            except ValueError as issue:
                error, status = str(issue), 400
            else:
                db.session.add(Measurement(user_id=current_user.id, kind=kind, taken=taken, value=value,
                                           value2=value2, context=context))
                if kind == 'weight' and values['unit'] != setting.weight_unit:
                    setting.weight_unit = values['unit']
                    db.session.merge(setting)
                db.session.commit()
                flash('Reading saved.')
                return back
        else:
            abort(400)
    days = measurements.RANGES[period][1]
    query = Measurement.query.filter_by(user_id=current_user.id, kind=kind)
    if days:
        query = query.filter(Measurement.taken >= datetime.now() - timedelta(days=days))
    rows = query.order_by(Measurement.taken, Measurement.id).all()
    readings = [measurements.Reading(row.id, row.taken, row.value, row.value2, row.context) for row in rows]
    glucose = db.session.get(GlucoseProfile, current_user.id)
    diabetic = bool(glucose and glucose.diabetic)
    graph, bands, insights = measurements.view(kind, readings, setting.weight_unit, setting.height_cm, diabetic)
    total = Measurement.query.filter_by(user_id=current_user.id, kind=kind).count()
    return render_template('measurements.html', active='home', kind=kind, period=period, graph=graph,
                           bands=bands, insights=insights, readings=list(reversed(readings))[:60],
                           total=total, values=values, setting=setting, error=error, diabetic=diabetic, coach=coach,
                           m=measurements, add_open=bool(error) or not total), status


def immunization_entries(user_id=None, *, include_wellness=False):
    entries = Immunization.query.filter_by(user_id=current_user.id if user_id is None else user_id)
    if not include_wellness:
        entries = entries.filter(~Immunization.detail.has(kind='wellness'))
    return entries.order_by(Immunization.given.desc(), Immunization.id.desc())


def tracker_profile(directory):
    profile = db.session.get(WellnessProfile, current_user.id)
    try:
        path = account_entry(directory, 'chart.json')
        fields = demographic_fields(json.loads(path.read_bytes())['items'])
    except (OSError, ValueError, KeyError, TypeError):
        fields = {}
    raw_birth = fields.get('date of birth', {}).get('value') if 'date of birth' in fields else (
        profile.birth.isoformat() if profile else None
    )
    try:
        birth = date.fromisoformat(raw_birth) if raw_birth else None
    except (TypeError, ValueError):
        birth = None
    sex = fields.get('biological sex', {}).get('value') if 'biological sex' in fields else (
        profile.sex if profile else ''
    )
    if isinstance(sex, dict):
        sex = sex.get('text', '')
    sex = str(sex or '').strip().casefold()
    return birth, {'f': 'female', 'm': 'male'}.get(sex, sex)


def immunization_question(question):
    text = question.strip().casefold().rstrip('?.')
    return bool(re.fullmatch(
        r'(?:(?:show|list|what are|what were|what is) )?(?:me )?my (?:recorded )?'
        r'(?:immunizations?|vaccinations?|vaccines?|vaccine history|shots)(?: on record)?|'
        r'what (?:immunizations?|vaccinations?|vaccines?|shots) (?:have i (?:had|received)|did i get)', text
    ))


@app.route('/modules/immunization', methods=['GET', 'POST'])
@app.route('/modules/immunization/<int:entry_id>/edit', methods=['GET', 'POST'])
@app.route('/wellness', methods=['GET', 'POST'])
@app.route('/wellness/<int:entry_id>/edit', methods=['GET', 'POST'])
@login_required
def immunization_tracker(entry_id=None):
    if not immunization_enabled():
        if entry_id is not None:
            abort(404)
        return redirect(url_for('install', app_name_file=IMMUNIZATION))
    entries = immunization_entries(include_wellness=True)
    entry = entries.filter_by(id=entry_id).first_or_404() if entry_id is not None else None
    directory = account_directory('summary_dir')
    birth, sex = tracker_profile(directory)
    recommendations = recommended_items(birth, sex)
    recommendation = request.args.get('recommendation', '')
    definition = RECOMMENDATIONS.get(recommendation) if recommendation in {row[0] for row in recommendations} else None
    values = {'vaccine': entry.vaccine, 'given': entry.given.isoformat(),
              'note': entry.note, 'attachment': entry.attachment or '', 'kind': entry.kind,
              'recommendation': (entry.detail.recommendation or '') if entry.detail else ''} if entry else {
        'vaccine': definition[0] if definition else '', 'given': date.today().isoformat() if definition else '', 'note': '', 'attachment': '',
        'kind': definition[1] if definition else 'immunization',
        'recommendation': recommendation if definition else '',
    }
    error, status = None, 200
    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'disable' and entry is None:
            db.session.delete(db.session.get(EnabledModule, (current_user.id, IMMUNIZATION)))
            db.session.commit()
            flash('Tracker disabled. Your entries are saved.')
            return redirect(url_for('home'), code=303)
        if action == 'delete' and entry is not None:
            WellnessEntryDetail.query.filter_by(entry_id=entry.id).delete()
            db.session.expire(entry)
            db.session.delete(entry)
            db.session.commit()
            flash('Entry deleted. Any linked file is still in Records.')
            return redirect(url_for('immunization_tracker'), code=303)
        if action in (None, 'save', 'done'):
            values = {field: request.form.get(field, values[field] if field == 'kind' else '').strip() for field in values}
            try:
                try:
                    given = date.fromisoformat(values['given'])
                except ValueError:
                    raise ValueError('Enter a valid date.') from None
                if (not 1 <= len(values['vaccine']) <= 120 or
                        len(values['note']) > 2000 or values['kind'] not in {'immunization', 'wellness'}):
                    raise ValueError('Enter a report or vaccine name. Keep notes under 2,000 characters.')
                key = values['recommendation']
                if action == 'done' and (not key or (entry and entry.person != 'Me') or given > date.today()):
                    raise ValueError('Enter a completion date through today for your recommendation.')
                if key and (key not in RECOMMENDATIONS or RECOMMENDATIONS[key][1] != values['kind']):
                    raise ValueError('Choose the entry type that matches the recommendation.')
                if values['attachment'] and not find_record(directory, values['attachment']):
                    raise ValueError('Choose a record from your account.')
                scanned = request.files.get('scan')
                names = health_attachments([scanned] if scanned and scanned.filename else [], directory, account_directory('ocr_files'))
            except (ValueError, FileExistsError) as issue:
                error, status = str(issue), 400
            except (ScannerUnavailable, OSError):
                error, status = 'The server could not save the attachment. Check storage and the upload scanner.', 503
            else:
                if entry is None:
                    entry = Immunization(user_id=current_user.id, person='Me')
                    db.session.add(entry)
                entry.vaccine, entry.given = values['vaccine'], given
                entry.note, entry.attachment = values['note'], names[0] if names else values['attachment'] or None
                db.session.flush()
                db.session.merge(WellnessEntryDetail(entry_id=entry.id, kind=values['kind'], recommendation=key or None))
                queue_health_files(current_user.id, directory, names)
                db.session.commit()
                flash('Marked done.' if action == 'done' else 'Immunization saved.' if values['kind'] == 'immunization' else 'Wellness report saved.')
                return redirect(url_for('immunization_tracker'), code=303)
        else:
            abort(400)
    rows = entries.all()
    tracked = {}
    by_name = {(definition[0].casefold(), definition[1]): key for key, definition in RECOMMENDATIONS.items()}
    for item in rows:
        if item.person != 'Me' or item.given > date.today():
            continue
        key = (item.detail.recommendation if item.detail else None) or by_name.get((item.vaccine.casefold(), item.kind))
        if key:
            tracked.setdefault(key, item)
    completed = sum(key in tracked for key, *_ in recommendations)
    score = completion_score(completed, len(recommendations))
    attachments = {record.name for record in list_records(directory)}
    return render_template('immunization.html', active='home', entries=rows, entry=entry, values=values,
                           attachments=attachments, error=error, birth=birth, sex=sex,
                           recommendations=recommendations, tracked=tracked, score=score, completed=completed), status


def parse_ibs_entry(form, kind):
    try:
        taken = datetime.fromisoformat(form.get('taken', '').strip())
    except ValueError:
        raise ValueError('Enter the date and time.') from None
    if taken > datetime.now() + timedelta(days=1) or taken.year < 1900:
        raise ValueError('Enter a date and time that is not in the future.')
    note = form.get('note', '').strip()
    if len(note) > 1000:
        raise ValueError('Keep the note under 1,000 characters.')
    if kind == 'food':
        meal, food = form.get('meal', ''), form.get('food', '').strip()
        if meal not in ibs.MEALS:
            raise ValueError('Choose breakfast, lunch, dinner, snack, or drink.')
        if not 1 <= len(food) <= 300:
            raise ValueError('Describe what you ate or drank (up to 300 characters).')
        return IbsEntry(kind='food', taken=taken, meal=meal, food=food, note=note)
    bristol = form.get('bristol', type=int)
    if bristol is not None and bristol not in ibs.BRISTOL:
        raise ValueError('Choose a stool type from 1 to 7.')
    symptoms = [key for key in ibs.SYMPTOMS if key in form.getlist('symptoms')]
    severity = form.get('severity', type=int)
    if severity is not None and not 0 <= severity <= 10:
        raise ValueError('Rate severity from 0 to 10.')
    if bristol is None and not symptoms and not severity:
        raise ValueError('Choose a stool type or at least one symptom.')
    return IbsEntry(kind='symptom', taken=taken, bristol=bristol, urgency=form.get('urgency') == '1',
                    symptoms=','.join(symptoms), severity=severity, note=note)


@app.route('/modules/ibs', methods=['GET', 'POST'])
@login_required
def ibs_tracker():
    if not module_enabled(IBS):
        return redirect(url_for('install', app_name_file=IBS))
    tab = request.values.get('tab', 'food')
    period = request.values.get('range', '30d')
    view = request.values.get('view', 'stool')
    if tab not in ibs.TABS or period not in measurements.RANGES or view not in ('stool', 'severity'):
        abort(404)
    now = datetime.now().replace(second=0, microsecond=0).isoformat(timespec='minutes')
    values = {'taken': now, 'meal': 'breakfast', 'food': '', 'note': '', 'bristol': None, 'urgency': False,
              'symptoms': [], 'severity': None}
    coach = {'question': '', 'reply': None, 'offline': False}
    error, status = None, 200
    if request.method == 'POST':
        action = request.form.get('action')
        back = redirect(url_for('ibs_tracker', tab=tab, range=period, view=view), code=303)
        if action == 'disable':
            db.session.delete(db.session.get(EnabledModule, (current_user.id, IBS)))
            db.session.commit()
            flash('IBS tracker removed from Home. Your entries are saved.')
            return redirect(url_for('home'), code=303)
        elif action == 'delete':
            entry = IbsEntry.query.filter_by(id=request.form.get('id', type=int), user_id=current_user.id).first_or_404()
            db.session.delete(entry)
            db.session.commit()
            flash('Entry deleted.')
            return back
        elif action in ('food', 'symptom') and tab == ('food' if action == 'food' else 'symptoms'):
            values.update({'taken': request.form.get('taken', now), 'meal': request.form.get('meal', 'breakfast'),
                           'food': request.form.get('food', ''), 'note': request.form.get('note', ''),
                           'bristol': request.form.get('bristol', type=int), 'urgency': request.form.get('urgency') == '1',
                           'symptoms': request.form.getlist('symptoms'), 'severity': request.form.get('severity', type=int)})
            try:
                entry = parse_ibs_entry(request.form, action)
            except ValueError as issue:
                error, status = str(issue), 400
            else:
                entry.user_id = current_user.id
                db.session.add(entry)
                db.session.commit()
                flags = ibs.food_flags(entry.food) if action == 'food' else []
                flash(f'Saved. High FODMAP: {", ".join(flags)}.' if flags else 'Saved.')
                return back
        elif action == 'ask' and tab == 'checker':
            coach['question'] = request.form.get('question', '').strip()[:300]
            if not coach['question']:
                error, status = 'Type a food or a question about one.', 400
            else:
                foods, _ = ibs.match_fodmap(coach['question'])
                try:
                    coach['reply'] = check_fodmap(coach['question'], ibs.prompt_entries(foods))
                except ModelUnavailable:
                    coach['reply'] = ibs.checker_fallback(foods)
                    coach['offline'] = True
        else:
            abort(400)
    days = measurements.RANGES[period][1]
    query = IbsEntry.query.filter_by(user_id=current_user.id)
    if days:
        query = query.filter(IbsEntry.taken >= datetime.now() - timedelta(days=days))
    rows = query.order_by(IbsEntry.taken, IbsEntry.id).all()
    foods = [row for row in rows if row.kind == 'food']
    symptoms = [row for row in rows if row.kind == 'symptom']
    graph, bands, insights = None, [], []
    if tab == 'food':
        graph, insights = ibs.food_chart(foods), ibs.food_insights(foods) + ibs.trigger_insights(symptoms, foods)
    elif tab == 'symptoms':
        (graph, bands), insights = ibs.symptom_chart(symptoms, view), ibs.symptom_insights(symptoms, foods)
    listed = list(reversed(foods if tab == 'food' else symptoms))[:60]
    return render_template('ibs.html', active='home', tab=tab, period=period, view=view, graph=graph, bands=bands,
                           insights=insights, entries=listed, values=values, coach=coach, error=error, m=measurements,
                           ibs=ibs, add_open=bool(error) or (tab != 'checker' and not listed)), status


@app.get('/modules/ibs/media/<name>')
@login_required
def ibs_media(name):
    from flask import send_from_directory

    if name not in ibs.EXERCISE_IMAGES:
        abort(404)
    return send_from_directory(ibs.MODULE_DIR, name, mimetype='image/webp', max_age=86400)


@app.route('/modules/anxiety', methods=['GET', 'POST'])
@login_required
def anxiety_tracker():
    if not module_enabled(ANXIETY):
        return redirect(url_for('install', app_name_file=ANXIETY))
    tab = request.values.get('tab', 'track')
    period = request.values.get('range', '30d')
    if tab not in anxiety.TABS or period not in measurements.RANGES:
        abort(404)
    now = datetime.now().replace(second=0, microsecond=0).isoformat(timespec='minutes')
    values = {'taken': now, 'suds': None, 'suds_after': None, 'trigger': '', 'thought': '', 'helpers': [], 'note': ''}
    answers = [None] * len(anxiety.GAD7_QUESTIONS)
    coach = {'thought': '', 'reply': None, 'offline': False, 'crisis': False}
    error, status = None, 200
    if request.method == 'POST':
        action = request.form.get('action')
        back = redirect(url_for('anxiety_tracker', tab=tab, range=period), code=303)
        if action == 'disable':
            db.session.delete(db.session.get(EnabledModule, (current_user.id, ANXIETY)))
            db.session.commit()
            flash('Anxiety module removed from Home. Your entries are saved.')
            return redirect(url_for('home'), code=303)
        elif action == 'delete':
            model = Gad7Result if tab == 'gad7' else AnxietyEntry
            entry = model.query.filter_by(id=request.form.get('id', type=int), user_id=current_user.id).first_or_404()
            db.session.delete(entry)
            db.session.commit()
            flash('Entry deleted.')
            return back
        elif action == 'suds' and tab == 'track':
            values.update({key: request.form.get(key, '').strip() for key in ('taken', 'trigger', 'thought', 'note')})
            values.update({'suds': request.form.get('suds', type=int), 'suds_after': request.form.get('suds_after', type=int),
                           'helpers': [key for key in anxiety.HELPERS if key in request.form.getlist('helpers')]})
            try:
                taken = datetime.fromisoformat(values['taken'])
            except ValueError:
                error, status = 'Enter the date and time.', 400
            else:
                if taken > datetime.now() + timedelta(days=1):
                    error, status = 'Enter a date and time that is not in the future.', 400
                elif values['suds'] not in anxiety.SUDS_LEVELS:
                    error, status = 'Choose how distressed you feel, from 0 to 100.', 400
                elif values['suds_after'] is not None and values['suds_after'] not in anxiety.SUDS_LEVELS:
                    error, status = 'Choose your distress after coping, from 0 to 100.', 400
                elif len(values['trigger']) > 200 or len(values['thought']) > 1000 or len(values['note']) > 1000:
                    error, status = 'Keep the trigger under 200 characters and notes under 1,000.', 400
                else:
                    db.session.add(AnxietyEntry(user_id=current_user.id, taken=taken, suds=values['suds'],
                                                suds_after=values['suds_after'], trigger=values['trigger'],
                                                thought=values['thought'], helpers=','.join(values['helpers']),
                                                note=values['note']))
                    db.session.commit()
                    if anxiety.CRISIS.search(values['thought'] + ' ' + values['note'] + ' ' + values['trigger']):
                        flash(anxiety.CRISIS_TEXT)
                    flash('Saved.')
                    return back
        elif action == 'gad7' and tab == 'gad7':
            answers = [request.form.get(f'q{index}', type=int) for index in range(len(anxiety.GAD7_QUESTIONS))]
            if any(answer not in range(4) for answer in answers):
                error, status = 'Answer all seven questions.', 400
            else:
                score = sum(answers)
                db.session.add(Gad7Result(user_id=current_user.id, taken=datetime.now().replace(microsecond=0),
                                          answers=''.join(map(str, answers)), score=score))
                db.session.commit()
                strongest = [anxiety.GAD7_QUESTIONS[index] for index, answer in enumerate(answers) if answer >= 2][:3]
                try:
                    coach['reply'] = gad7_support(score, anxiety.gad7_severity(score)[1], strongest)
                    if score >= 10:
                        coach['reply'] += ('\n\nWith a score of 10 or more, it is worth talking with a clinician. '
                                           'CBT and other treatments work well for anxiety.')
                except ModelUnavailable:
                    coach['reply'] = anxiety.gad7_fallback(score)
                    coach['offline'] = True
                coach['score'] = score
        elif action == 'reframe' and tab == 'tools':
            coach['thought'] = request.form.get('thought', '').strip()[:500]
            if not coach['thought']:
                error, status = 'Write the thought that is bothering you.', 400
            else:
                coach['crisis'] = bool(anxiety.CRISIS.search(coach['thought']))
                try:
                    coach['reply'] = reframe_thought(coach['thought'])
                except ModelUnavailable:
                    coach['reply'] = anxiety.reframe_fallback(coach['thought'])
                    coach['offline'] = True
        else:
            abort(400)
    days = measurements.RANGES[period][1]
    since = datetime.now() - timedelta(days=days) if days else datetime.min
    entries = AnxietyEntry.query.filter(AnxietyEntry.user_id == current_user.id, AnxietyEntry.taken >= since) \
        .order_by(AnxietyEntry.taken, AnxietyEntry.id).all()
    results = Gad7Result.query.filter(Gad7Result.user_id == current_user.id, Gad7Result.taken >= since) \
        .order_by(Gad7Result.taken, Gad7Result.id).all()
    last_gad7 = Gad7Result.query.filter_by(user_id=current_user.id).order_by(Gad7Result.taken.desc()).first()
    graph, insights, listed = None, [], []
    if tab == 'track':
        graph, insights, listed = anxiety.suds_chart(entries), anxiety.suds_insights(entries, last_gad7), entries
    elif tab == 'gad7':
        graph, insights, listed = anxiety.gad7_chart(results), anxiety.gad7_insights(results), results
    return render_template('anxiety.html', active='home', tab=tab, period=period, graph=graph, insights=insights,
                           entries=list(reversed(listed))[:60], values=values, answers=answers, coach=coach,
                           error=error, m=measurements, anx=anxiety,
                           add_open=bool(error) or (tab == 'track' and not listed)), status


@app.get('/modules/anxiety/media/<name>')
@login_required
def anxiety_media(name):
    from flask import send_from_directory

    if name not in anxiety.MEDIA:
        abort(404)
    return send_from_directory(anxiety.MEDIA_DIR, name, max_age=86400)


@app.route('/modules/strep', methods=['GET', 'POST'])
@login_required
def strep_tracker():
    if not module_enabled(STREP):
        return redirect(url_for('install', app_name_file=STREP))
    tab = request.values.get('tab', 'check')
    period = request.values.get('range', '30d')
    if tab not in strep.TABS or period not in measurements.RANGES:
        abort(404)
    now = datetime.now().replace(second=0, microsecond=0).isoformat(timespec='minutes')
    latest_log = StrepLog.query.filter_by(user_id=current_user.id).order_by(StrepLog.taken.desc()).first()
    unit = latest_log.temp_unit if latest_log else 'C'
    values = {'taken': now, 'temp': '', 'unit': unit, 'pain': None, 'symptoms': [], 'test': '', 'antibiotic': False, 'note': ''}
    check = {'age': None, 'criteria': [], 'history': False, 'red_flags': []}
    coach = {'question': '', 'reply': None, 'offline': False, 'result': None}
    error, status = None, 200
    if request.method == 'POST':
        action = request.form.get('action')
        back = redirect(url_for('strep_tracker', tab=tab, range=period), code=303)
        if action == 'disable':
            db.session.delete(db.session.get(EnabledModule, (current_user.id, STREP)))
            db.session.commit()
            flash('Strep throat module removed from Home. Your entries are saved.')
            return redirect(url_for('home'), code=303)
        elif action == 'delete':
            model = StrepCheck if tab == 'check' else StrepLog
            entry = model.query.filter_by(id=request.form.get('id', type=int), user_id=current_user.id).first_or_404()
            db.session.delete(entry)
            db.session.commit()
            flash('Entry deleted.')
            return back
        elif action == 'check' and tab == 'check':
            check = {'age': request.form.get('age'), 'criteria': [key for key in strep.CRITERIA if key in request.form.getlist('criteria')],
                     'history': request.form.get('history') == '1',
                     'red_flags': [key for key in strep.RED_FLAGS if key in request.form.getlist('red_flags')]}
            if check['age'] not in strep.AGES:
                error, status = 'Choose an age range.', 400
            else:
                result = strep.assess(check['age'], check['criteria'], check['history'], check['red_flags'])
                db.session.add(StrepCheck(user_id=current_user.id, taken=datetime.now().replace(microsecond=0),
                                          age=check['age'], criteria=','.join(check['criteria']), history=check['history'],
                                          red_flags=','.join(check['red_flags']), score=result['score']))
                db.session.commit()
                coach['result'] = result
                try:
                    coach['reply'] = strep_support({'score': result['score'], 'chance': result['chance'],
                                                    'advice': result['advice'], 'age': strep.AGES[check['age']][0],
                                                    'signs': [strep.CRITERIA[key] for key in check['criteria']]})
                except ModelUnavailable:
                    coach['reply'] = strep.check_fallback(result)
                    coach['offline'] = True
        elif action == 'log' and tab == 'track':
            values.update({'taken': request.form.get('taken', now).strip(), 'temp': request.form.get('temp', '').strip(),
                           'unit': request.form.get('unit', 'C'), 'pain': request.form.get('pain', type=int),
                           'symptoms': [key for key in strep.DIARY_SYMPTOMS if key in request.form.getlist('symptoms')],
                           'test': request.form.get('test', ''), 'antibiotic': request.form.get('antibiotic') == '1',
                           'note': request.form.get('note', '').strip()})
            try:
                try:
                    taken = datetime.fromisoformat(values['taken'])
                except ValueError:
                    raise ValueError('Enter the date and time.') from None
                if taken > datetime.now() + timedelta(days=1):
                    raise ValueError('Enter a date and time that is not in the future.')
                if values['unit'] not in ('C', 'F') or values['test'] not in strep.TESTS:
                    raise ValueError('Choose a temperature unit and test result from the lists.')
                temp_c = None
                if values['temp']:
                    try:
                        reading = float(values['temp'])
                    except ValueError:
                        raise ValueError('Enter the temperature as a number.') from None
                    temp_c = (reading - 32) * 5 / 9 if values['unit'] == 'F' else reading
                    if not 34 <= temp_c <= 43:
                        raise ValueError('Enter a temperature between 34 and 43 °C (93 and 109 °F).')
                if values['pain'] is not None and not 0 <= values['pain'] <= 10:
                    raise ValueError('Rate throat pain from 0 to 10.')
                if len(values['note']) > 1000:
                    raise ValueError('Keep the note under 1,000 characters.')
                if temp_c is None and values['pain'] is None and not values['symptoms'] and not values['test'] \
                        and not values['antibiotic'] and not values['note']:
                    raise ValueError('Add a temperature, throat pain, a symptom, or a test result.')
            except ValueError as issue:
                error, status = str(issue), 400
            else:
                db.session.add(StrepLog(user_id=current_user.id, taken=taken, temp_c=round(temp_c, 2) if temp_c else None,
                                        temp_unit=values['unit'], pain=values['pain'], symptoms=','.join(values['symptoms']),
                                        test=values['test'], antibiotic=values['antibiotic'], note=values['note']))
                db.session.commit()
                flash('Saved.')
                return back
        elif action == 'ask' and tab == 'learn':
            coach['question'] = request.form.get('question', '').strip()[:300]
            if not coach['question']:
                error, status = 'Type a question.', 400
            else:
                try:
                    coach['reply'] = strep_question(coach['question'], strep.FACTS)
                except ModelUnavailable:
                    coach['reply'] = 'The local model isn’t available right now. The chapters below cover the basics.'
                    coach['offline'] = True
        else:
            abort(400)
    days = measurements.RANGES[period][1]
    since = datetime.now() - timedelta(days=days) if days else datetime.min
    logs = StrepLog.query.filter(StrepLog.user_id == current_user.id, StrepLog.taken >= since) \
        .order_by(StrepLog.taken, StrepLog.id).all()
    checks = StrepCheck.query.filter_by(user_id=current_user.id).order_by(StrepCheck.taken.desc()).limit(20).all()
    graph, bands, insights = None, [], []
    if tab == 'track':
        (graph, bands), insights = strep.diary_chart(logs, unit), strep.diary_insights(logs, checks[0] if checks else None, unit)
    listed = list(reversed(logs))[:60] if tab == 'track' else checks
    return render_template('strep.html', active='home', tab=tab, period=period, graph=graph, bands=bands, insights=insights,
                           entries=listed, values=values, check=check, coach=coach, error=error, unit=unit,
                           m=measurements, st=strep, add_open=bool(error) or (tab == 'track' and not logs)), status


@app.get('/modules/strep/media/<name>')
@login_required
def strep_media(name):
    from flask import send_from_directory

    if name not in strep.MEDIA:
        abort(404)
    return send_from_directory(strep.MEDIA_DIR, name, max_age=86400)


def apple_health_upload_path(user_id):
    return Path(app.instance_path) / 'apple_health' / f'{user_id}.export'


def apple_health_rows(metrics, since, until):
    rows = defaultdict(list)
    if metrics:
        for row in AppleHealthDay.query.filter(AppleHealthDay.user_id == current_user.id, AppleHealthDay.metric.in_(metrics),
                                               AppleHealthDay.day >= since, AppleHealthDay.day <= until) \
                .order_by(AppleHealthDay.day):
            rows[row.metric].append(row)
    return rows


@app.route('/modules/applehealth', methods=['GET', 'POST'])
@login_required
def applehealth_tracker():
    if not module_enabled(APPLE_HEALTH):
        return redirect(url_for('install', app_name_file=APPLE_HEALTH))
    ah = applehealth
    job = db.session.get(AppleHealthImport, current_user.id)
    busy = bool(job and job.state in ('queued', 'running'))
    metrics = {metric.metric: metric for metric in AppleHealthMetric.query.filter_by(user_id=current_user.id)}
    tab = request.values.get('tab') or ('overview' if metrics else 'import')
    if tab not in ah.TABS:
        abort(404)
    error, status = None, 200
    coach = {'reply': None, 'offline': False}
    back = redirect(url_for('applehealth_tracker', tab=tab), code=303)
    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'disable':
            db.session.delete(db.session.get(EnabledModule, (current_user.id, APPLE_HEALTH)))
            db.session.commit()
            flash('Apple Health removed from Home. Your imported data is saved.')
            return redirect(url_for('home'), code=303)
        elif action == 'upload' and tab == 'import':
            upload = request.files.get('export')
            name = secure_filename(upload.filename or '') if upload else ''
            if busy:
                error, status = 'An import is already running. Wait for it to finish.', 409
            elif not name or Path(name).suffix.lower() not in ('.zip', '.xml'):
                error, status = 'Choose the export.zip from the Health app (or its export.xml).', 400
            else:
                target = apple_health_upload_path(current_user.id)
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                partial = target.with_suffix('.part')
                try:
                    upload.save(partial)
                    with open(partial, 'rb') as head:
                        start = head.read(64)
                    if not (zipfile.is_zipfile(partial) or start.lstrip(b'\xef\xbb\xbf \r\n\t').startswith(b'<')):
                        raise ValueError
                    os.replace(partial, target)
                except ValueError:
                    partial.unlink(missing_ok=True)
                    error, status = 'This file is not a zip or XML file. Upload the export.zip from the Health app.', 400
                except OSError:
                    partial.unlink(missing_ok=True)
                    error, status = 'The server could not save the export. Check free space on the data volume.', 503
                else:
                    values = dict(user_id=current_user.id, state='queued', filename=name[:200],
                                  uploaded=datetime.now().replace(microsecond=0), finished=None, available=0, attempts=0,
                                  routes=request.form.get('routes') == '1', clinical=request.form.get('clinical') == '1',
                                  progress=0, message=None)
                    db.session.execute(insert(AppleHealthImport).values(**values).on_conflict_do_update(
                        index_elements=['user_id'], set_={key: values[key] for key in values if key != 'user_id'}))
                    db.session.commit()
                    flash('Export received. It is being imported in the background; this page updates by itself.')
                    return redirect(url_for('applehealth_tracker', tab='import'), code=303)
        elif action == 'delete' and tab == 'import':
            if busy:
                error, status = 'Wait for the import to finish before deleting.', 409
            else:
                for table in (*APPLE_HEALTH_TABLES, AppleHealthImport):
                    table.query.filter_by(user_id=current_user.id).delete(synchronize_session=False)
                db.session.commit()
                apple_health_upload_path(current_user.id).unlink(missing_ok=True)
                flash('Apple Health data deleted from this account.')
                return back
        elif action != 'summarize' or tab != 'overview':
            abort(400)
    anchor = max((metric.last for metric in metrics.values() if ah.visible(metric)), default=date.today())
    view = {'anchor': anchor, 'metrics': metrics, 'job': job, 'busy': busy}
    view['distance_unit'] = ah.distance_unit(metrics)
    if tab == 'overview' and metrics:
        rows = apple_health_rows([*ah.KEY_METRICS, 'RingMove', 'RingMoveGoal'], anchor - timedelta(days=150), anchor)
        nights = AppleHealthSleep.query.filter(AppleHealthSleep.user_id == current_user.id,
                                               AppleHealthSleep.night > anchor - timedelta(days=31)) \
            .order_by(AppleHealthSleep.night).all()
        view['cards'] = ah.key_cards(metrics, rows, anchor)
        view['insights'] = ah.overview_insights(metrics, rows, nights, anchor)
        if request.method == 'POST':
            try:
                coach['reply'] = apple_health_summary({'data_through': anchor.isoformat(),
                                                       'findings': [note['text'] for note in view['insights']],
                                                       'cards': [f"{card['label']}: {card['value']} ({card['caption']})"
                                                                 for card in view['cards']]})
            except ModelUnavailable:
                coach['reply'] = ah.overview_fallback(view['insights'])
                coach['offline'] = True
    elif tab == 'metrics' and metrics:
        choices = sorted((metric for metric in metrics.values() if ah.visible(metric)),
                         key=lambda metric: (list(ah.GROUPS).index(metric.group), metric.label))
        selected = metrics.get(request.values.get('metric')) or metrics.get('StepCount') or choices[0]
        period = request.values.get('range', '90d')
        if period not in measurements.RANGES or not ah.visible(selected):
            abort(404)
        days = measurements.RANGES[period][1]
        since = anchor - timedelta(days=days - 1) if days else date.min
        rows = apple_health_rows([selected.metric], since, anchor)[selected.metric]
        graph, bands = ah.metric_chart(selected, rows)
        view.update(choices=choices, selected=selected, period=period, graph=graph, bands=bands, stats=ah.stats(rows),
                    recent=list(reversed(rows))[:14])
    elif tab == 'sleep':
        period = request.values.get('range', '30d')
        if period not in ah.SLEEP_RANGES:
            abort(404)
        latest = AppleHealthSleep.query.filter_by(user_id=current_user.id).order_by(AppleHealthSleep.night.desc()).first()
        nights = []
        if latest:
            nights = AppleHealthSleep.query.filter(
                AppleHealthSleep.user_id == current_user.id,
                AppleHealthSleep.night > latest.night - timedelta(days=ah.SLEEP_RANGES[period][1])) \
                .order_by(AppleHealthSleep.night).all()
        summary = ah.sleep_stats(nights)
        view.update(period=period, nights=nights, graph=ah.sleep_chart(nights), summary=summary,
                    insights=ah.sleep_insights(summary))
    elif tab == 'workouts':
        period = request.values.get('range', '90d')
        if period not in ah.WORKOUT_RANGES:
            abort(404)
        query = AppleHealthWorkout.query.filter_by(user_id=current_user.id)
        latest = query.order_by(AppleHealthWorkout.start.desc()).first()
        workouts, chosen = [], None
        if latest:
            days = ah.WORKOUT_RANGES[period][1]
            if days:
                query = query.filter(AppleHealthWorkout.start >= latest.start - timedelta(days=days))
            workouts = query.order_by(AppleHealthWorkout.start.desc()).all()
        if request.values.get('workout'):
            chosen = AppleHealthWorkout.query.filter_by(id=request.values.get('workout', type=int),
                                                        user_id=current_user.id).first_or_404()
        view.update(period=period, workouts=workouts[:60], count=len(workouts), chosen=chosen,
                    totals=ah.workout_totals(workouts),
                    weeks=ah.weekly_minutes(workouts, latest.start.date()) if latest else None)
    return render_template('applehealth.html', active='home', tab=tab, view=view, coach=coach, error=error, ah=ah,
                           m=measurements), status


def run_apple_health_job():
    """Claim and import one uploaded export. The lease lets a restarted worker pick it up again."""
    now = int(time())
    job = AppleHealthImport.query.filter(AppleHealthImport.state.in_(('queued', 'running')),
                                         AppleHealthImport.available <= now).order_by(AppleHealthImport.uploaded).first()
    if job is None:
        return False
    user_id, attempts, include_routes, include_clinical = job.user_id, job.attempts + 1, job.routes, job.clinical
    if not AppleHealthImport.query.filter_by(user_id=user_id, state=job.state, available=job.available).update(
            {'state': 'running', 'available': now + 600, 'attempts': attempts, 'progress': 0}, synchronize_session=False):
        db.session.rollback()
        return True
    db.session.commit()
    claimed = AppleHealthImport.query.filter_by(user_id=user_id, state='running', attempts=attempts)
    path = apple_health_upload_path(user_id)

    def finish(state, message=None, **extra):
        claimed.update({'state': state, 'message': message, 'finished': datetime.now().replace(microsecond=0), **extra},
                       synchronize_session=False)
        db.session.commit()
        path.unlink(missing_ok=True)

    if attempts > 2:
        finish('failed', 'The import stopped twice before finishing. Try a newer export.')
        return True

    def progress(count):
        claimed.update({'progress': count, 'available': int(time()) + 600}, synchronize_session=False)
        db.session.commit()

    try:
        result = applehealth.parse_export(path, include_routes, progress, include_clinical)
    except applehealth.ExportError as issue:
        finish('failed', str(issue))
        return True
    except (OSError, EOFError, zipfile.BadZipFile, RuntimeError, ValueError):
        finish('failed', 'The export could not be read. Export it again from the Health app and upload the new zip.')
        return True
    if not claimed.first():
        db.session.rollback()
        return True
    for table in APPLE_HEALTH_TABLES:
        table.query.filter_by(user_id=user_id).delete(synchronize_session=False)
    for table, rows in ((AppleHealthMetric, result['metrics']), (AppleHealthDay, result['days']),
                        (AppleHealthSleep, result['sleep']), (AppleHealthWorkout, result['workouts'])):
        for index in range(0, len(rows), 5000):
            db.session.execute(insert(table), [{'user_id': user_id, **row} for row in rows[index:index + 5000]])
    summary = result['summary']
    owner = db.session.get(User, user_id)
    if result['clinical'] and owner:
        try:
            directory, added = store_apple_health_records(owner, result['clinical'])
        except OSError:
            summary['warning'] = 'Provider records could not be saved to Records. Check free space on the data volume.'
        else:
            queue_health_files(user_id, directory, added)
            summary.update(clinical_files=len(result['clinical']), clinical_added=len(added))
    finish('ready', summary['warning'], progress=summary['records'], summary=json.dumps(summary))
    return True


def store_apple_health_records(owner, documents):
    """Write provider records as text files in the account's Records (and its search mirror).
    Returns the records folder and the names that are new or changed, which then need analysis."""
    paths = owner.get_paths()
    directory, mirror = Path(paths['summary_dir']), Path(paths['ocr_files'])
    if directory.is_symlink() or mirror.is_symlink():
        raise OSError('The records folder is unavailable.')
    changed = []
    for document in documents:
        data = document['text'].encode()
        target = directory / document['name']
        if target.is_file() and target.read_bytes() == data:
            continue
        for base in (directory, mirror):
            path = base / document['name']
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.upload-', delete=False) as staged:
                staged.write(data)
            os.chmod(staged.name, 0o600)
            os.replace(staged.name, path)
        changed.append(document['name'])
    return directory, changed


def fitbit_upload_path(user_id):
    return Path(app.instance_path) / 'fitbit' / f'{user_id}.zip'


def fitbit_rows(metrics, since, until):
    rows = defaultdict(list)
    if metrics:
        for row in FitbitDay.query.filter(FitbitDay.user_id == current_user.id, FitbitDay.metric.in_(metrics),
                                          FitbitDay.day >= since, FitbitDay.day <= until).order_by(FitbitDay.day):
            rows[row.metric].append(row)
    return rows


@app.route('/modules/fitbit', methods=['GET', 'POST'])
@login_required
def fitbit_tracker():
    if not module_enabled(FITBIT):
        return redirect(url_for('install', app_name_file=FITBIT))
    fb, ah = fitbit, applehealth
    job = db.session.get(FitbitImport, current_user.id)
    busy = bool(job and job.state in ('queued', 'running'))
    metrics = {metric.metric: metric for metric in FitbitMetric.query.filter_by(user_id=current_user.id)}
    tab = request.values.get('tab') or ('overview' if metrics else 'import')
    if tab not in fb.PAGES:
        abort(404)
    error, status = None, 200
    coach = {'reply': None, 'offline': False}
    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'disable':
            db.session.delete(db.session.get(EnabledModule, (current_user.id, FITBIT)))
            db.session.commit()
            flash('Fitbit removed from Home. Your imported data is saved.')
            return redirect(url_for('home'), code=303)
        elif action == 'upload' and tab == 'import':
            upload = request.files.get('export')
            name = secure_filename(upload.filename or '') if upload else ''
            if busy:
                error, status = 'An import is already running. Wait for it to finish.', 409
            elif not name or Path(name).suffix.lower() != '.zip':
                error, status = 'Choose the zip file from Google Takeout.', 400
            else:
                target = fitbit_upload_path(current_user.id)
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                partial = target.with_suffix('.part')
                try:
                    upload.save(partial)
                    if not zipfile.is_zipfile(partial):
                        raise ValueError
                    os.replace(partial, target)
                except ValueError:
                    partial.unlink(missing_ok=True)
                    error, status = 'This file is not a zip. Upload the zip from Google Takeout.', 400
                except OSError:
                    partial.unlink(missing_ok=True)
                    error, status = 'The server could not save the export. Check free space on the data volume.', 503
                else:
                    values = dict(user_id=current_user.id, state='queued', filename=name[:200],
                                  uploaded=datetime.now().replace(microsecond=0), finished=None, available=0, attempts=0,
                                  progress=0, message=None)
                    db.session.execute(insert(FitbitImport).values(**values).on_conflict_do_update(
                        index_elements=['user_id'], set_={key: values[key] for key in values if key != 'user_id'}))
                    db.session.commit()
                    flash('Export received. It is being imported in the background; this page updates by itself.')
                    return redirect(url_for('fitbit_tracker', tab='import'), code=303)
        elif action == 'delete' and tab == 'import':
            if busy:
                error, status = 'Wait for the import to finish before deleting.', 409
            else:
                for table in (*FITBIT_TABLES, FitbitImport):
                    table.query.filter_by(user_id=current_user.id).delete(synchronize_session=False)
                db.session.commit()
                fitbit_upload_path(current_user.id).unlink(missing_ok=True)
                flash('Fitbit data deleted from this account.')
                return redirect(url_for('fitbit_tracker', tab='import'), code=303)
        elif action != 'summarize' or tab != 'overview':
            abort(400)
    anchor = max((metric.last for metric in metrics.values()), default=date.today())
    view = {'anchor': anchor, 'metrics': metrics, 'job': job, 'busy': busy}
    if tab == 'overview' and metrics:
        rows = fitbit_rows([*fb.KEY_METRICS, 'VeryActiveMinutes', 'FairlyActiveMinutes'], anchor - timedelta(days=150), anchor)
        nights = FitbitSleep.query.filter(FitbitSleep.user_id == current_user.id,
                                          FitbitSleep.night > anchor - timedelta(days=30)).order_by(FitbitSleep.night).all()
        view['cards'] = ah.key_cards(metrics, rows, anchor, fb.KEY_METRICS)
        view['insights'] = fb.overview_insights(rows, nights, anchor)
        if request.method == 'POST':
            try:
                coach['reply'] = fitbit_summary({'data_through': anchor.isoformat(),
                                                 'findings': [note['text'] for note in view['insights']],
                                                 'cards': [f"{card['label']}: {card['value']} ({card['caption']})" for card in view['cards']]})
            except ModelUnavailable:
                coach['reply'] = ah.overview_fallback(view['insights'])
                coach['offline'] = True
    elif tab == 'activity' and metrics:
        period = request.values.get('range', '28d')
        if period not in fb.HEATMAP_DAYS:
            abort(404)
        days = fb.HEATMAP_DAYS[period]
        intraday = FitbitIntraday.query.filter(FitbitIntraday.user_id == current_user.id, FitbitIntraday.steps.isnot(None),
                                               FitbitIntraday.day > anchor - timedelta(days=days)).order_by(FitbitIntraday.day).all()
        rows = fitbit_rows(['StepCount', *(name for name, _, _ in fb.INTENSITY)], anchor - timedelta(days=days - 1), anchor)
        exercises = FitbitExercise.query.filter_by(user_id=current_user.id).order_by(FitbitExercise.start.desc()).limit(20).all()
        view.update(period=period, heatmap=fb.steps_heatmap([(row.day, json.loads(row.steps)) for row in intraday], days),
                    steps=fb.daily_bars(rows['StepCount'], fb.STEP_GOAL), intensity=fb.stacked_minutes(rows, days),
                    exercises=exercises, distance_unit=ah.distance_unit(metrics))
    elif tab == 'heart' and metrics:
        days = FitbitIntraday.query.filter(FitbitIntraday.user_id == current_user.id, FitbitIntraday.heart.isnot(None))
        latest = days.order_by(FitbitIntraday.day.desc()).first()
        chosen = None
        if latest:
            try:
                wanted = date.fromisoformat(request.values.get('day', '')) if request.values.get('day') else latest.day
            except ValueError:
                abort(404)
            chosen = days.filter(FitbitIntraday.day == wanted).first()
        values = json.loads(chosen.heart) if chosen else []
        resting = db.session.get(FitbitDay, (current_user.id, 'RestingHeartRate', chosen.day)) if chosen else None
        trend = fitbit_rows(['RestingHeartRate', 'HeartRateVariabilityRMSSD'], anchor - timedelta(days=89), anchor)
        charts = [(metrics[name], ah.metric_chart(metrics[name], trend[name])[0]) for name in ('RestingHeartRate', 'HeartRateVariabilityRMSSD')
                  if name in metrics and trend[name]]
        view.update(chosen=chosen, latest=latest, graph=fb.heart_day_chart(values, chosen.day, resting.value if resting else None) if chosen else None,
                    day_stats=fb.heart_summary(values), resting=resting, trends=charts,
                    previous=days.filter(FitbitIntraday.day < chosen.day).order_by(FitbitIntraday.day.desc()).first() if chosen else None,
                    following=days.filter(FitbitIntraday.day > chosen.day).order_by(FitbitIntraday.day).first() if chosen else None)
    elif tab == 'sleep':
        period = request.values.get('range', '30d')
        if period not in fb.TIMELINE_NIGHTS:
            abort(404)
        latest = FitbitSleep.query.filter_by(user_id=current_user.id).order_by(FitbitSleep.night.desc()).first()
        nights = FitbitSleep.query.filter(FitbitSleep.user_id == current_user.id,
                                          FitbitSleep.night > latest.night - timedelta(days=fb.TIMELINE_NIGHTS[period])) \
            .order_by(FitbitSleep.night).all() if latest else []
        scores = [row.value for row in fitbit_rows(['SleepScore'], nights[0].night, nights[-1].night)['SleepScore']] if nights else []
        summary = fb.sleep_stats(nights)
        view.update(period=period, nights=nights, timeline=fb.sleep_timeline(nights), summary=summary,
                    insights=fb.sleep_insights(summary, scores))
    elif tab == 'trends' and metrics:
        choices = sorted(metrics.values(), key=lambda metric: (list(ah.GROUPS).index(metric.group), metric.label))
        selected = metrics.get(request.values.get('metric')) or metrics.get('StepCount') or choices[0]
        period = request.values.get('range', '90d')
        if period not in measurements.RANGES:
            abort(404)
        days = measurements.RANGES[period][1]
        rows = fitbit_rows([selected.metric], anchor - timedelta(days=days - 1) if days else date.min, anchor)[selected.metric]
        graph, bands = ah.metric_chart(selected, rows)
        view.update(choices=choices, selected=selected, period=period, graph=graph, bands=bands, stats=ah.stats(rows),
                    recent=list(reversed(rows))[:14])
    return render_template('fitbit.html', active='home', tab=tab, view=view, coach=coach, error=error, fb=fb, ah=ah,
                           m=measurements), status


def run_fitbit_job():
    """Claim and import one uploaded Takeout zip; same lease rules as the Apple Health import."""
    now = int(time())
    job = FitbitImport.query.filter(FitbitImport.state.in_(('queued', 'running')),
                                    FitbitImport.available <= now).order_by(FitbitImport.uploaded).first()
    if job is None:
        return False
    user_id, attempts = job.user_id, job.attempts + 1
    if not FitbitImport.query.filter_by(user_id=user_id, state=job.state, available=job.available).update(
            {'state': 'running', 'available': now + 600, 'attempts': attempts, 'progress': 0}, synchronize_session=False):
        db.session.rollback()
        return True
    db.session.commit()
    claimed = FitbitImport.query.filter_by(user_id=user_id, state='running', attempts=attempts)
    path = fitbit_upload_path(user_id)

    def finish(state, message=None, **extra):
        claimed.update({'state': state, 'message': message, 'finished': datetime.now().replace(microsecond=0), **extra},
                       synchronize_session=False)
        db.session.commit()
        path.unlink(missing_ok=True)

    if attempts > 2:
        finish('failed', 'The import stopped twice before finishing. Try a new Takeout export.')
        return True

    def progress(count):
        claimed.update({'progress': count, 'available': int(time()) + 600}, synchronize_session=False)
        db.session.commit()

    try:
        result = fitbit.parse_export(path, progress, server_zone=os.environ.get('TZ'))
    except applehealth.ExportError as issue:
        finish('failed', str(issue))
        return True
    except (OSError, EOFError, zipfile.BadZipFile, RuntimeError, ValueError):
        finish('failed', 'The export could not be read. Make a new Takeout export and upload that zip.')
        return True
    if not claimed.first():
        db.session.rollback()
        return True
    for table in FITBIT_TABLES:
        table.query.filter_by(user_id=user_id).delete(synchronize_session=False)
    for table, rows in ((FitbitMetric, result['metrics']), (FitbitDay, result['days']), (FitbitIntraday, result['intraday']),
                        (FitbitSleep, result['sleep']), (FitbitExercise, result['exercises'])):
        for index in range(0, len(rows), 5000):
            db.session.execute(insert(table), [{'user_id': user_id, **row} for row in rows[index:index + 5000]])
    summary = result['summary']
    message = None if summary['zone'] else ('The export has no time zone, so heart rate and steps are shown in UTC.')
    finish('ready', message, progress=summary['samples'], summary=json.dumps(summary))
    return True


@app.get('/specialties')
@login_required
def specialty_catalog():
    packages = []
    for agent in SCOPES:
        try:
            packages.append(bundled_package(agent)[0])
        except (OSError, ValueError):
            continue
    active = {entry.agent: entry.version for entry in SpecialtyAccess.query.filter_by(user_id=current_user.id)}
    return render_template('specialties.html', active='ask', packages=packages, enabled=active)


@app.get('/specialties/<agent>/package')
@login_required
def download_specialty(agent):
    package, data = specialty_package(agent)
    return send_file(io.BytesIO(data), as_attachment=True, download_name=f'{agent}-v{package.version}.json',
                     mimetype='application/json')


def specialty_package(agent):
    try:
        return bundled_package(agent)
    except (ValueError, OSError):
        abort(404)


@app.route('/specialties/<agent>', methods=['GET', 'POST'])
@login_required
def specialty_agent(agent):
    package, _ = specialty_package(agent)
    access = db.session.get(SpecialtyAccess, (current_user.id, agent))
    enabled = bool(access and access.version == package.version)
    context = summary = error = None
    status = 200
    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'enable':
            statement = insert(SpecialtyAccess).values(user_id=current_user.id, agent=agent,
                                                       version=package.version, revision=secrets.token_urlsafe(24))
            db.session.execute(statement.on_conflict_do_update(
                index_elements=['user_id', 'agent'], set_={'version': statement.excluded.version,
                                                          'revision': statement.excluded.revision}))
            db.session.commit()
            return redirect(url_for('specialty_agent', agent=agent), code=303)
        if action == 'disable':
            if access:
                db.session.delete(access)
                db.session.commit()
            return redirect(url_for('specialty_agent', agent=agent), code=303)
        if not enabled or action not in {'review', 'summarize'}:
            abort(403)
        try:
            context, = account_health_reads([('get_health_context', {'field': package.field})], access)
        except HealthReadUnavailable:
            error, status = 'The local record service could not read the approved information. Try again.', 503
        else:
            if action == 'summarize' and context['entries']:
                entries = [{key: entry[key] for key in ('date', 'title', 'excerpt')} for entry in context['entries']]
                try:
                    summary = summarize_specialty(package.purpose, entries)
                except ModelUnavailable:
                    error = 'The local model could not write a summary. Your original entries are shown below.'
    return render_template('specialty_agent.html', active='ask', package=package, enabled=enabled,
                           context=context, summary=summary, error=error), status


@app.get('/pi')
@login_required
def pi():
    enabled = {entry.module for entry in EnabledModule.query.filter_by(user_id=current_user.id)}
    return render_template('module_catalog.html', active='home', modules=MODULES, native=NATIVE_MODULES,
                           enabled=enabled)


@app.get('/install')
@login_required
def install():
    module = request.args.get('app_name_file', '')
    if module not in MODULES:
        abort(404)
    name, description = MODULES[module]
    return render_template('install.html', active='home', module=module, name=name, description=description,
                           native=NATIVE_MODULES[module], enabled=module_enabled(module))


@app.post('/execute_script')
@login_required
def execute_script():
    """Add a built-in module to this account's Home."""
    module = request.form.get('module', '')
    if module not in NATIVE_MODULES:
        abort(404)
    db.session.execute(insert(EnabledModule).values(user_id=current_user.id, module=module).on_conflict_do_nothing())
    db.session.commit()
    flash(f'{MODULES[module][0]} added to Home.')
    return redirect(url_for(NATIVE_MODULES[module]), code=303)


@app.errorhandler(400)
@app.errorhandler(403)
@app.errorhandler(404)
@app.errorhandler(409)
@app.errorhandler(413)
@app.errorhandler(422)
def page_error(error):
    help_text = {
        403: 'You do not have access to this page.',
        404: 'This page or record could not be found.',
        413: ('Keep the Apple Health export under 4 GB.' if request.path == '/modules/applehealth' else
              'Keep the Fitbit Takeout zip under 8 GB.' if request.path == '/modules/fitbit' else
              'Keep the backup ZIP under 8 GB.' if request.path == '/settings/restore' else
              'Keep each file under 25 MB and the full upload under 128 MB.'),
    }
    return render_template('page_error.html', message=help_text.get(error.code, error.description)), error.code


def apple_health_worker():
    """Background importer for Apple Health and Fitbit exports; started once per server process."""
    from threading import Thread
    from time import sleep

    def run():
        while True:
            try:
                with app.app_context():
                    did_work = run_apple_health_job() or run_fitbit_job()
            except Exception as error:  # keep the loop alive; the lease retries the job
                app.logger.error('Device import failed (%s)', type(error).__name__)
                did_work = False
            if not did_work:
                sleep(3)

    Thread(target=run, name='apple-health-import', daemon=True).start()


if __name__ == '__main__':
    with app.app_context():
        db.create_all()
    apple_health_worker()
    app.run(os.environ.get('DARNAHI_BIND', '0.0.0.0'), port=3001)
