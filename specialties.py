"""Verify the bundled declarative specialty catalog and its exact scopes."""
import base64
import json
from functools import lru_cache
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import BaseModel, ConfigDict, Field

CATALOG_DIR = Path(__file__).with_name('specialty_catalog')
SCOPES = {'immunization': 'immunizations', 'mental-health': 'mental_health_notes', 'ibs': 'ibs_notes'}
NOTE_CATEGORIES = {'general': 'General note', 'mental_health_notes': 'Mental health', 'ibs_notes': 'IBS symptoms'}


class Package(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True, strict=True)
    id: str
    version: int = Field(ge=1)
    context_schema: int
    field: str
    name: str = Field(min_length=1, max_length=60)
    purpose: str = Field(min_length=1, max_length=220)
    access: str = Field(min_length=1, max_length=220)
    next_step: str = Field(min_length=1, max_length=260)


def canonical(manifest):
    return json.dumps(manifest, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()


def verify_package(data):
    if len(data) > 8192:
        raise ValueError('Package exceeds the size limit')
    try:
        envelope = json.loads(data)
        if set(envelope) != {'manifest', 'signature'}:
            raise ValueError('Unexpected package fields')
        public = Ed25519PublicKey.from_public_bytes(bytes.fromhex((CATALOG_DIR / 'publisher.pub').read_text().strip()))
        public.verify(base64.b64decode(envelope['signature'], validate=True), canonical(envelope['manifest']))
        package = Package.model_validate(envelope['manifest'])
        if SCOPES.get(package.id) != package.field or package.context_schema != 1:
            raise ValueError('Unsupported specialty scope')
    except (OSError, InvalidSignature, TypeError, ValueError, KeyError) as error:
        raise ValueError('Package signature or manifest could not be verified') from error
    return package


@lru_cache(maxsize=len(SCOPES))
def bundled_package(agent_id):
    if agent_id not in SCOPES:
        raise ValueError('Unknown specialty agent')
    data = (CATALOG_DIR / f'{agent_id}.json').read_bytes()
    package = verify_package(data)
    if package.id != agent_id:
        raise ValueError('Package does not match its catalog entry')
    return package, data
