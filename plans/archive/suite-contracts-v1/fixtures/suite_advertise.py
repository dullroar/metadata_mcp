"""Portable v1 discovery for one server. Use only reviewed, public descriptors.

Pass the native tools/list schemas as {name: (input_schema, output_schema)}.
Keep roots, native probe results and private requests out of the descriptor set.
"""
import base64
import hashlib
import hmac
import json
import re
import secrets
import struct
import time
from copy import deepcopy


REVIEWED_PROTOCOL = '2025-11-25'
_KEY = secrets.token_bytes(32)


def _encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def schema_digest(input_schema, output_schema, protocol):
    return hashlib.sha256(_encode([input_schema, output_schema, protocol])).hexdigest()


def error(server, code):
    return dict(contract_version=1, server=server, status='error', operations=[],
                next_cursor=None, warnings=[code])


def valid_request(query):
    if not isinstance(query, dict) or query.keys() - {'contract_version', 'tool', 'limit', 'cursor'}:
        return False
    version, limit = query.get('contract_version'), query.get('limit', 20)
    tool, cursor = query.get('tool', 'all'), query.get('cursor', '-')
    return (type(version) is int and version == 1 and type(limit) is int and 1 <= limit <= 100
            and isinstance(tool, str) and re.fullmatch('[a-z][a-z0-9_-]{0,63}', tool) is not None
            and isinstance(cursor, str) and 1 <= len(cursor) <= 4096)


def page(server, descriptors, schemas, protocol, query):
    """Serve a stable page. A cursor expires after five minutes or a restart."""
    if not valid_request(query):
        return error(server, 'invalid_request')
    tool, limit = query.get('tool'), query.get('limit', 20)
    if tool is None and schemas.keys() != descriptors.keys():
        return error(server, 'listing_changed')
    names = sorted(descriptors) if tool is None else [name for name in descriptors if name == tool]
    digests = {name: schema_digest(*schemas[name], protocol) for name in schemas}
    rows = []
    for name in names:
        # Check the reviewed schemas independently of the client's protocol.
        # Report the digest for this session, including its negotiated version.
        if (name not in schemas or descriptors[name]['tool'] != name or
                schema_digest(*schemas[name], REVIEWED_PROTOCOL) != descriptors[name]['schema_digest']):
            return error(server, 'contract_changed')
        rows.append(dict(descriptors[name], schema_digest=digests[name]))

    def token(index, expires):
        data = struct.pack('!IQ', index, expires)
        scope = _encode([server, 1, tool, limit, descriptors, digests])
        signature = hmac.digest(_KEY, data + scope, 'sha256')
        return base64.urlsafe_b64encode(data + signature).decode('ascii')

    start = 0
    now = int(time.monotonic())
    if 'cursor' in query:
        cursor = query['cursor']
        try:
            data = base64.b64decode(cursor, altchars=b'-_', validate=True)
            start, expires = struct.unpack('!IQ', data[:-hashlib.sha256().digest_size])
        except (ValueError, struct.error):
            return error(server, 'stale_cursor')
        if expires <= now or not hmac.compare_digest(cursor, token(start, expires)):
            return error(server, 'stale_cursor')
    end = start + limit
    return dict(contract_version=1, server=server, status='ok',
                operations=deepcopy(rows[start:end]),
                next_cursor=token(end, now + 300) if end < len(names) else None, warnings=[])
