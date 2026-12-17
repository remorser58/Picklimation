"""Shared stateless MCP envelope. Legacy clients retain their initialize handshake."""
CURRENT = '2026-07-28'
PREFIX = 'io.modelcontextprotocol/'
PROTOCOL = PREFIX + 'protocolVersion'
CAPABILITIES = PREFIX + 'clientCapabilities'


def metadata(params):
    meta = params.get('_meta') if isinstance(params, dict) else None
    return meta if isinstance(meta, dict) else {}


def modern(method, params):
    meta = metadata(params)
    return method == 'server/discover' or PROTOCOL in meta or CAPABILITIES in meta


def error(rid, code, message, **data):
    value = {'code': code, 'message': message}
    if data:
        value['data'] = data
    return {'jsonrpc': '2.0', 'id': rid, 'error': value}


def validate(rid, method, params):
    meta = metadata(params)
    version = meta.get(PROTOCOL)
    if not isinstance(version, str) or not isinstance(meta.get(CAPABILITIES), dict):
        return error(rid, -32602, 'Expected protocolVersion and clientCapabilities in _meta')
    if version != CURRENT:
        return error(rid, -32022, 'Unsupported protocol version', supported=[CURRENT], requested=version)
    if method not in ('server/discover', 'tools/list', 'tools/call'):
        return error(rid, -32601, 'Unknown method')
    if method == 'tools/call' and (not isinstance(params.get('name'), str)
                                   or not isinstance(params.get('arguments', {}), dict)):
        return error(rid, -32602, 'Expected tool name and argument object')
    return None


def discover(name, version, instructions):
    return {'supportedVersions': [CURRENT], 'capabilities': {'tools': {}},
            '_meta': {PREFIX + 'serverInfo': {'name': name, 'version': version}},
            'instructions': instructions}


def complete(method, result):
    if method in ('server/discover', 'tools/list'):
        result.update(ttlMs=0, cacheScope='private')
    return {**result, 'resultType': 'complete'}
