from django.conf import settings
from django.db import transaction
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema, OpenApiParameter
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle

from accounts.models import User
from ai_providers.services import configured_routes
from ai_tutor.services import Conflict
from prompts.models import PromptTemplate
from reporting.services import audit
from .models import Note, NoteGeneration
from .notes_serializers import NoteSerializer, NoteWriteSerializer, NoteUpdateSerializer, GenerateNoteSerializer, NoteGenerationSerializer, NotesCapabilitiesSerializer
from .notes_services import ensure_capacity, request_generation, fail_generation, recover_generations


class NoteViewSet(viewsets.ModelViewSet):
    queryset = Note.objects.none()
    serializer_class = NoteSerializer
    http_method_names = ['get', 'post', 'patch', 'delete', 'head', 'options']
    throttle_scope = 'ai'

    def get_throttles(self):
        return super().get_throttles() + ([ScopedRateThrottle()] if self.action == 'generate' else [])

    def get_queryset(self):
        rows = Note.objects.filter(owner=self.request.user)
        params = self.request.query_params
        if 'search' in params:
            from django.db.models import Q
            text = serializers.CharField(max_length=200).run_validation(params['search'])
            rows = rows.filter(Q(title__icontains=text) | Q(body__icontains=text))
        if 'topic' in params:
            rows = rows.filter(topic_id=serializers.UUIDField().run_validation(params['topic']))
        if 'bookmarked' in params:
            rows = rows.filter(bookmarked=serializers.BooleanField().run_validation(params['bookmarked']))
        if 'style' in params:
            rows = rows.filter(style=serializers.ChoiceField(choices=Note._meta.get_field('style').choices).run_validation(params['style']))
        return rows

    @extend_schema(parameters=[OpenApiParameter('search', str), OpenApiParameter('topic', str), OpenApiParameter('style', str), OpenApiParameter('bookmarked', bool)])
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    @extend_schema(request=NoteWriteSerializer, responses={201: NoteSerializer})
    @transaction.atomic
    def create(self, request, *args, **kwargs):
        user = User.objects.select_for_update().get(pk=request.user.pk)
        recover_generations(user)
        ensure_capacity(user)
        serializer = NoteWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        note = serializer.save(owner=user)
        audit(user, 'note.create', note)
        return Response(NoteSerializer(note).data, status=201)

    @extend_schema(request=NoteUpdateSerializer, responses=NoteSerializer, description='PATCH requires the current revision in the JSON body; stale updates return 409.')
    @transaction.atomic
    def partial_update(self, request, *args, **kwargs):
        User.objects.select_for_update().get(pk=request.user.pk)
        note = get_object_or_404(self.get_queryset().select_for_update(), pk=kwargs['pk'])
        revision = serializers.IntegerField(min_value=1).run_validation(request.data.get('revision'))
        if note.revision != revision:
            raise Conflict('Note changed. Reload the latest revision before editing.')
        serializer = NoteUpdateSerializer(note, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        changed_body = 'body' in serializer.validated_data and serializer.validated_data['body'] != note.body
        note = serializer.save(revision=note.revision + 1, user_edited=note.user_edited or changed_body)
        if changed_body:
            # Generated structure/citations must never describe user-replaced text.
            note.content = {}
            note.save(update_fields=['content', 'updated_at'])
        audit(request.user, 'note.update', note, {'revision': note.revision})
        return Response(NoteSerializer(note).data)

    @transaction.atomic
    def destroy(self, request, *args, **kwargs):
        User.objects.select_for_update().get(pk=request.user.pk)
        note = get_object_or_404(self.get_queryset().select_for_update(), pk=kwargs['pk'])
        if 'revision' in request.query_params and note.revision != serializers.IntegerField(min_value=1).run_validation(request.query_params['revision']):
            raise Conflict('Note changed. Reload before deleting it.')
        audit(request.user, 'note.delete', note)
        note.delete()
        return Response(status=204)

    @extend_schema(request=GenerateNoteSerializer, responses={200: NoteGenerationSerializer, 202: NoteGenerationSerializer})
    @action(detail=False, methods=['post'])
    def generate(self, request):
        serializer = GenerateNoteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        job = request_generation(request.user, serializer.validated_data)
        return Response(NoteGenerationSerializer(job).data, status=202 if job.state in ['queued', 'running'] else 200)

    @extend_schema(responses=NoteGenerationSerializer)
    @action(detail=False, methods=['get'], url_path=r'generations/(?P<request_id>[0-9a-f-]{36})')
    def generation_status(self, request, request_id=None):
        job = get_object_or_404(NoteGeneration.objects.select_related('note'), owner=request.user, request_id=request_id)
        if job.state in ['queued', 'running']:
            recover_generations(request.user)
            job.refresh_from_db()
        return Response(NoteGenerationSerializer(job).data)

    @extend_schema(responses=NoteGenerationSerializer(many=True))
    @action(detail=False, methods=['get'], url_path='generations')
    def generations(self, request):
        recover_generations(request.user)
        page = self.paginate_queryset(NoteGeneration.objects.filter(owner=request.user).select_related('note'))
        return self.get_paginated_response(NoteGenerationSerializer(page, many=True).data)

    @extend_schema(request=None, responses=NoteGenerationSerializer)
    @action(detail=False, methods=['post'], url_path=r'generations/(?P<request_id>[0-9a-f-]{36})/cancel')
    def cancel_generation(self, request, request_id=None):
        job = get_object_or_404(NoteGeneration, owner=request.user, request_id=request_id)
        if job.state == 'completed':
            raise Conflict('Notes already saved. Delete the saved note if no longer needed.')
        job = fail_generation(job.pk, 'cancelled')
        return Response(NoteGenerationSerializer(job).data)

    @extend_schema(responses=NotesCapabilitiesSerializer)
    @action(detail=False, methods=['get'])
    def capabilities(self, request):
        return Response({
            'generation_available': bool(PromptTemplate.objects.filter(task='notes', is_active=True, active_version__status='published').exists() and any(settings.AI_PROVIDER_KEYS.get(route.model.provider.code) for route in configured_routes('notes'))),
            'transcription_available': bool(settings.TUTOR_TRANSCRIPTION_MODEL and settings.AI_PROVIDER_KEYS.get('openai')),
            'max_source_chars': settings.NOTES_MAX_SOURCE_CHARS, 'max_sources': 5, 'audio_max_bytes': settings.TUTOR_AUDIO_MAX_BYTES,
            'styles': [value for value, _ in Note._meta.get_field('style').choices if value != 'manual'],
            'languages': ['en', 'hi', 'hinglish'],
        })
