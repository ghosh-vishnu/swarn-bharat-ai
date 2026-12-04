from django.conf import settings
from django.core.files.uploadhandler import FileUploadHandler
from rest_framework.exceptions import APIException


class UploadTooLarge(APIException):
    status_code = 413
    default_detail = "Upload exceeds the configured size limit."
    default_code = "upload_too_large"


class BoundedUploadHandler(FileUploadHandler):
    def __init__(self, request, maximum):
        super().__init__(request)
        self.maximum = maximum
        self.received = 0

    def handle_raw_input(
        self, input_data, META, content_length, boundary, encoding=None
    ):
        if content_length and content_length > self.maximum + 100_000:
            raise UploadTooLarge()

    def receive_data_chunk(self, raw_data, start):
        self.received += len(raw_data)
        if self.received > self.maximum:
            raise UploadTooLarge()
        return raw_data

    def file_complete(self, file_size):
        return None


class BoundedUploadMixin:
    upload_limit_setting = ""

    def initialize_request(self, request, *args, **kwargs):
        maximum = getattr(settings, self.upload_limit_setting)
        request.upload_handlers.insert(0, BoundedUploadHandler(request, maximum))
        return super().initialize_request(request, *args, **kwargs)
