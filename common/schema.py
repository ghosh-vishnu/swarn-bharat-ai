def envelope_responses(result, generator, request, public):
    """Describe the JSON envelope actually emitted by the renderer."""
    for path in result.get('paths', {}).values():
        for operation in path.values():
            if not isinstance(operation, dict):
                continue
            for code, response in operation.get('responses', {}).items():
                for mime, content in response.get('content', {}).items():
                    if mime != 'application/json':
                        continue
                    payload = content.get('schema', {})
                    failed = str(code).startswith(('4', '5'))
                    content['schema'] = {
                        'type': 'object',
                        'required': ['success', 'data', 'errors'],
                        'properties': {
                            'success': {'type': 'boolean', 'enum': [not failed]},
                            'data': {'nullable': True} if failed else payload,
                            'errors': payload if failed else {'nullable': True},
                        },
                    }
    return result
