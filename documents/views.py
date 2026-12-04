from django.db import transaction
from django.http import FileResponse
from django.conf import settings
from django.http import Http404
from django.db.models import Q
from rest_framework.exceptions import ValidationError
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle

from common.permissions import IsAcademyAdmin
from common.uploads import BoundedUploadMixin

from . import services
from .models import Document, DocumentConversation
from .rag import answer
from .serializers import (
    AnswerSerializer,
    AskSerializer,
    DocumentClassificationSerializer,
    DocumentSerializer,
    SummarySerializer,
    UploadSerializer,
    ChunkSerializer, DocumentConversationSerializer, ConversationAskSerializer,
)
from .storage import private_storage


class DocumentViewSet(
    BoundedUploadMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    upload_limit_setting = 'DOCUMENT_MAX_BYTES'
    serializer_class = DocumentSerializer
    queryset = Document.objects.all()
    parser_classes = [MultiPartParser, FormParser]
    throttle_scope = "ai"

    def get_throttles(self):
        if self.action in {"ask", "summary", "create", "upload", "reprocess"}:
            return super().get_throttles() + [ScopedRateThrottle()]
        return super().get_throttles()

    def get_queryset(self):
        queryset = Document.objects.filter(owner=self.request.user).exclude(state='deleting')
        return filter_documents(queryset, self.request.query_params) if self.action == 'list' else queryset

    @extend_schema(responses=dict)
    @action(detail=False, methods=['get'])
    def capabilities(self, request):
        from .runtime import runtime_status
        status = runtime_status()
        return Response({**status, 'max_bytes': settings.DOCUMENT_MAX_BYTES,
                         'storage_bytes': settings.DOCUMENT_USER_STORAGE_BYTES,
                         'formats': ['pdf', 'docx', 'pptx', 'ppt', 'txt']})

    @extend_schema(request=UploadSerializer, responses={201: DocumentSerializer})
    @action(
        detail=False,
        methods=["post"],
        parser_classes=[MultiPartParser, FormParser],
        url_path="upload",
    )
    def upload(self, request):
        serializer = UploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data.copy()
        file = values.pop('file')
        doc = services.upload(request.user, file, classification=values)
        return Response(DocumentSerializer(doc).data, status=201)

    @extend_schema(request=DocumentClassificationSerializer, responses=DocumentSerializer)
    @action(detail=True, methods=['patch'], parser_classes=[JSONParser])
    def classification(self, request, pk=None):
        with transaction.atomic():
            from accounts.models import User
            User.objects.select_for_update().get(pk=request.user.pk)
            from django.shortcuts import get_object_or_404
            doc = get_object_or_404(self.get_queryset().select_for_update(), pk=pk)
            serializer = DocumentClassificationSerializer(doc, data=request.data, partial=True)
            serializer.is_valid(raise_exception=True)
            doc = serializer.save()
        return Response(DocumentSerializer(doc).data)

    @extend_schema(request=UploadSerializer, responses={201: DocumentSerializer})
    def create(self, request):
        return self.upload(request)

    @action(detail=True, methods=["get"])
    def status(self, request, pk=None):
        return Response(DocumentSerializer(self.get_object()).data)

    @extend_schema(responses={(200, "application/octet-stream"): bytes})
    @action(detail=True, methods=["get"])
    def preview(self, request, pk=None):
        doc = self.get_object()
        if not services.scan_cleared(doc):
            from rest_framework.exceptions import PermissionDenied

            raise PermissionDenied(
                "Preview unavailable until document passes scanning."
            )
        try:
            stream = private_storage().open(doc.storage_key, 'rb')
        except FileNotFoundError:
            raise Http404('Original file is unavailable.') from None
        response = FileResponse(
            stream,
            as_attachment=True,
            filename=doc.name,
            content_type="application/octet-stream",
        )
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response

    @action(detail=True, methods=["post"])
    def reprocess(self, request, pk=None):
        return Response(
            DocumentSerializer(services.reprocess(request.user, pk)).data, status=202
        )

    @extend_schema(request=AskSerializer, responses=AnswerSerializer)
    @action(detail=True, methods=["post"], parser_classes=[JSONParser])
    def ask(self, request, pk=None):
        serializer = AskSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(
            AnswerSerializer(answer(request.user, pk, serializer.validated_data)).data
        )

    @extend_schema(request=SummarySerializer, responses=AnswerSerializer)
    @action(detail=True, methods=["post"], parser_classes=[JSONParser])
    def summary(self, request, pk=None):
        serializer = SummarySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(
            AnswerSerializer(
                answer(request.user, pk, serializer.validated_data, summary=True)
            ).data
        )

    @extend_schema(responses=AnswerSerializer(many=True))
    @action(detail=True, methods=["get"])
    def messages(self, request, pk=None):
        queryset = self.get_object().scoped_answers.all()
        # Include records created before multi-document history was introduced.
        from .models import DocumentAnswer
        queryset = DocumentAnswer.objects.filter(Q(pk__in=queryset.values('pk')) | Q(document_id=pk)).distinct()
        queryset = filter_answers(queryset, request.query_params)
        page = self.paginate_queryset(queryset)
        return self.get_paginated_response(AnswerSerializer(page, many=True).data)

    @extend_schema(responses=AnswerSerializer(many=True))
    @action(detail=True, methods=['get'])
    def answers(self, request, pk=None):
        return self.messages(request, pk)

    @extend_schema(responses=ChunkSerializer(many=True))
    @action(detail=True, methods=['get'], url_path='text')
    def extracted_text(self, request, pk=None):
        doc = self.get_object()
        if doc.state != 'completed' or not services.scan_cleared(doc):
            raise services.Conflict('Document is not ready.')
        chunks = doc.chunks.filter(generation=doc.generation).order_by('position')
        query = request.query_params.get('q', '').strip()
        if len(query) > 500:
            raise ValidationError({'q': 'Search text must not exceed 500 characters.'})
        if query:
            chunks = chunks.filter(text__icontains=query)
        if request.query_params.get('source_page'):
            try:
                page_number = int(request.query_params['source_page'])
                if page_number < 1:
                    raise ValueError
            except ValueError:
                raise ValidationError({'source_page': 'Enter a positive page number.'}) from None
            chunks = chunks.filter(page=page_number)
        page = self.paginate_queryset(chunks)
        return self.get_paginated_response(ChunkSerializer(page, many=True).data)

    def perform_destroy(self, instance):
        services.delete(self.request.user, instance.pk)


class DocumentMonitorViewSet(
    mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet
):
    permission_classes = [IsAcademyAdmin]
    serializer_class = DocumentSerializer
    queryset = Document.objects.all()

    def get_queryset(self):
        return filter_documents(Document.objects.all(), self.request.query_params)

    @extend_schema(responses=dict)
    @action(detail=False, methods=['get'])
    def runtime(self, request):
        from .runtime import runtime_status
        return Response(runtime_status(probe=request.query_params.get('probe') == 'true'))


def filter_documents(queryset, params):
    for field in ['state', 'file_type']:
        if params.get(field):
            queryset = queryset.filter(**{field: params[field]})
    if params.get('q'):
        queryset = queryset.filter(name__icontains=params['q'][:200])
    return queryset


def filter_answers(queryset, params):
    if params.get('request_id'):
        import uuid
        try:
            request_id = uuid.UUID(params['request_id'])
        except ValueError:
            raise ValidationError({'request_id': 'Enter a valid UUID.'}) from None
        queryset = queryset.filter(request_id=request_id)
    return queryset


class DocumentConversationViewSet(viewsets.ModelViewSet):
    serializer_class = DocumentConversationSerializer
    queryset = DocumentConversation.objects.all()
    http_method_names = ['get', 'post', 'patch', 'delete', 'head', 'options']
    throttle_scope = 'ai'

    def get_queryset(self):
        return DocumentConversation.objects.filter(owner=self.request.user).prefetch_related('documents')

    def get_throttles(self):
        return super().get_throttles() + ([ScopedRateThrottle()] if self.action == 'ask' else [])

    def perform_create(self, serializer):
        from django.contrib.auth import get_user_model
        with transaction.atomic():
            get_user_model().objects.select_for_update().get(pk=self.request.user.pk)
            documents = list(Document.objects.select_for_update().filter(owner=self.request.user,
                pk__in=[doc.pk for doc in serializer.validated_data['documents']]).order_by('id'))
            if len(documents) != len(serializer.validated_data['documents']) or any(doc.state != 'completed' or not services.scan_cleared(doc) for doc in documents):
                raise services.Conflict('All selected documents must be processed and scanned.')
            if len({doc.subject_id for doc in documents if doc.subject_id}) > 1:
                raise ValidationError('Choose documents from one subject.')
            serializer.save(owner=self.request.user)

    def perform_destroy(self, instance):
        from django.contrib.auth import get_user_model
        from django.utils import timezone
        with transaction.atomic():
            get_user_model().objects.select_for_update().get(pk=self.request.user.pk)
            instance = self.get_queryset().select_for_update().get(pk=instance.pk)
            if instance.answers.filter(state='running', deadline__gt=timezone.now()).exists():
                raise services.Conflict('Wait for active answers before deleting.')
            for run in instance.answers.filter(state='running'):
                services.fail_answer(run.pk, 'request_expired')
            instance.delete()

    @extend_schema(request=ConversationAskSerializer, responses=AnswerSerializer)
    @action(detail=True, methods=['post'])
    def ask(self, request, pk=None):
        conversation = self.get_object()
        serializer = ConversationAskSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        doc = conversation.documents.order_by('id').first()
        if not doc:
            raise services.Conflict('Conversation documents are unavailable.')
        return Response(AnswerSerializer(answer(request.user, doc.pk, serializer.validated_data, conversation=conversation)).data)

    @extend_schema(responses=AnswerSerializer(many=True))
    @action(detail=True, methods=['get'])
    def answers(self, request, pk=None):
        page = self.paginate_queryset(filter_answers(self.get_object().answers.all(), request.query_params))
        return self.get_paginated_response(AnswerSerializer(page, many=True).data)
