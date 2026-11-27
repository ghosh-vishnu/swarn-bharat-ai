from rest_framework.renderers import JSONRenderer


class EnvelopeRenderer(JSONRenderer):
    def render(self, data, accepted_media_type=None, renderer_context=None):
        response = (renderer_context or {}).get('response')
        failed = response is not None and response.status_code >= 400
        payload = {'success': not failed, 'data': None if failed else data,
                   'errors': data if failed else None}
        return super().render(payload, accepted_media_type, renderer_context)
