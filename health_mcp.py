"""Private stdio MCP transport for the Flask host and its scoped health reads."""
import asyncio
import os
import sys
from pathlib import Path
from typing import Annotated, Literal

if sys.version_info < (3, 11):
    from exceptiongroup import ExceptionGroup

from itsdangerous import BadData, URLSafeTimedSerializer
from pydantic import BaseModel, Field

PROTOCOL = '2025-11-25'
GENERAL_TOOLS = ('search_records', 'get_record_excerpt', 'get_chart_section')
SPECIALTY_TOOL = 'get_health_context'
GRANT_LIFETIME = 30
ROOT = Path(__file__).resolve().parent
Section = Literal['medications', 'history', 'allergies']
ContextField = Literal['immunizations', 'mental_health_notes', 'ibs_notes']


class HealthReadUnavailable(Exception):
    pass


class Passage(BaseModel):
    filename: str
    page: int | None
    version: str
    excerpt: str


class ChartSection(BaseModel):
    schema_version: int = 1
    available: bool
    sections: dict[Section, list[dict[str, str]]]


class HealthEntry(BaseModel):
    date: str
    title: str
    excerpt: str = ''
    note_id: int | None = None


class HealthContext(BaseModel):
    schema_version: int = 1
    field: ContextField
    entries: list[HealthEntry]


def signer(secret):
    return URLSafeTimedSerializer(secret, salt='darnahi-private-mcp-v1')


def make_grant(secret, *, user_id, revision, agent=None, activation=None):
    return signer(secret).dumps({'account': user_id, 'revision': revision, 'agent': agent, 'activation': activation})


async def exchange(environment, calls):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from mcp.types import LATEST_PROTOCOL_VERSION

    if LATEST_PROTOCOL_VERSION != PROTOCOL:
        raise HealthReadUnavailable('Unexpected MCP SDK protocol')
    params = StdioServerParameters(command=sys.executable, args=[str(Path(__file__).resolve())],
                                  env=environment, cwd=ROOT)

    async def run():
        with open(os.devnull, 'w') as diagnostics:
            async with stdio_client(params, errlog=diagnostics) as (reader, writer):
                async with ClientSession(reader, writer) as session:
                    if (await session.initialize()).protocolVersion != PROTOCOL:
                        raise HealthReadUnavailable('Unexpected MCP protocol')
                    if calls is None:
                        return (await session.list_tools()).tools
                    results = []
                    for name, arguments in calls:
                        result = await session.call_tool(name, arguments)
                        if result.isError or result.structuredContent is None:
                            raise HealthReadUnavailable('The requested records could not be read')
                        results.append(result.structuredContent)
                    return results

    try:
        # asyncio.timeout() needs Python 3.11; wait_for works on 3.10 too.
        return await asyncio.wait_for(run(), 10)
    except (OSError, ExceptionGroup, TimeoutError, asyncio.TimeoutError) as error:
        raise HealthReadUnavailable('The local record service is unavailable') from error


def health_reads(grant, *, instance, record_root, calls):
    # Only the subprocess gets the signed grant. No tool schema accepts it or an account ID.
    environment = {'DARNAHI_MCP_GRANT': grant, 'DARNAHI_INSTANCE_PATH': str(instance),
                   'DARNAHI_RECORD_ROOT': str(record_root), 'PYTHONDONTWRITEBYTECODE': '1'}
    if configured := os.environ.get('DARNAHI_SECRET_KEY'):
        environment['DARNAHI_SECRET_KEY'] = configured
    for key in ('DARNAHI_EMBEDDING_MODEL', 'DARNAHI_OLLAMA_HOST', 'DARNAHI_OLLAMA_PORT'):
        if configured := os.environ.get(key):
            environment[key] = configured
    try:
        return asyncio.run(exchange(environment, calls))
    except ImportError as error:
        raise HealthReadUnavailable('The local MCP SDK is unavailable') from error


def record_version(record):
    return f'{record.modified:x}-{record.size:x}'


def serve():
    from mcp.server.fastmcp import FastMCP
    from mcp.server.fastmcp.exceptions import ToolError

    import darna
    from chart_intelligence import chart_facts, read_chart
    from records import find_record
    from specialties import bundled_package

    grant = os.environ.pop('DARNAHI_MCP_GRANT', '')
    server = FastMCP('Darnahi Health')

    def authorize(tool, field=None):
        try:
            claims = signer(darna.app.secret_key).loads(grant, max_age=GRANT_LIFETIME)
            account = darna.db.session.get(darna.User, claims['account'])
            if not account or darna.password_revision(account) != claims['revision']:
                raise ValueError
            agent = claims['agent']
            if agent is None and tool in GENERAL_TOOLS:
                return account
            if agent and tool == SPECIALTY_TOOL:
                package, _ = bundled_package(agent)
                access = darna.db.session.get(darna.SpecialtyAccess, (account.id, agent))
                if access and access.revision == claims['activation'] and access.version == package.version and package.field == field:
                    return account
        except (BadData, OSError, ValueError, KeyError, TypeError):
            pass
        raise ToolError('Read access has expired or is unavailable for this tool')

    def search_records(query: Annotated[str, Field(min_length=1, max_length=2000)]) -> dict[str, list[Passage]]:
        """Find indexed passages from the signed-in account's current record versions."""
        with darna.app.app_context():
            account = authorize('search_records')
            directory = darna.account_directory('summary_dir', account)
            matches = darna.indexed_excerpts(directory, query, account.id)
            return {'passages': [Passage(filename=record.name, page=chunk['page'], version=record_version(record),
                                        excerpt=chunk['text'][:1000]) for record, chunk in matches][:5]}

    def get_record_excerpt(filename: Annotated[str, Field(min_length=1, max_length=255)],
                           version: Annotated[str, Field(min_length=1, max_length=50)],
                           page: Annotated[int | None, Field(ge=1)] = None) -> dict[str, list[Passage]]:
        """Read an excerpt from an account-owned, indexed record version."""
        import json

        with darna.app.app_context():
            account = authorize('get_record_excerpt')
            record = find_record(darna.account_directory('summary_dir', account), filename)
            analysis = darna.db.session.get(darna.RecordAnalysis, (account.id, filename))
            if not analysis or not analysis.matches(record) or version != record_version(record):
                raise ToolError('The requested record version is unavailable')
            chunks = (chunk for chunk in json.loads(analysis.chunks) if page is None or chunk['page'] == page)
            passages = []
            for chunk in chunks:
                passages.append(Passage(filename=filename, page=chunk['page'], version=version, excerpt=chunk['text'][:1000]))
                if len(passages) == 3:
                    break
            return {'passages': passages}

    def get_chart_section(sections: Annotated[list[Section], Field(min_length=1, max_length=3)]) -> ChartSection:
        """Read selected medication, history, or allergy fields from Chartit."""
        with darna.app.app_context():
            account = authorize('get_chart_section')
            directory = darna.account_directory('summary_dir', account)
            path = directory / 'chart.json'
            try:
                if path.is_symlink():
                    raise ValueError
                facts = chart_facts(read_chart(path))
            except (OSError, ValueError):
                return ChartSection(available=False, sections={})
            return ChartSection(available=True, sections={section: [
                {key: value[:280] for key, value in row.items()} for row in facts[section][:25]
            ] for section in sections})

    def get_health_context(field: ContextField) -> HealthContext:
        """Read only the field approved for this enabled specialty agent."""
        with darna.app.app_context():
            account = authorize(SPECIALTY_TOOL, field)
            if field == 'immunizations':
                rows = darna.immunization_entries(account.id).filter_by(person='Me').limit(12)
                entries = [HealthEntry(date=row.given.isoformat(), title=row.vaccine) for row in rows]
            else:
                rows = darna.PersonalNote.query.join(darna.PersonalNoteCategory).filter(
                    darna.PersonalNote.user_id == account.id, darna.PersonalNoteCategory.category == field
                ).order_by(darna.PersonalNote.date.desc(), darna.PersonalNote.id.desc()).limit(8)
                entries = [HealthEntry(date=row.date.isoformat(), title=row.title,
                                       excerpt=row.body[:360], note_id=row.id) for row in rows]
            return HealthContext(field=field, entries=entries)

    try:
        claims = signer(darna.app.secret_key).loads(grant, max_age=GRANT_LIFETIME)
        names = (SPECIALTY_TOOL,) if claims['agent'] else GENERAL_TOOLS
    except (BadData, KeyError):
        names = ()
    for function in (search_records, get_record_excerpt, get_chart_section, get_health_context):
        if function.__name__ in names:
            server.add_tool(function)
    server.run(transport='stdio')


if __name__ == '__main__':
    serve()
