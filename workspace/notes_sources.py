"""Resolve owned/approved sources in full; never silently truncate a PDF or chapter."""
import hashlib
import json

from django.conf import settings
from django.shortcuts import get_object_or_404
from rest_framework.exceptions import ValidationError

from ai_tutor.models import VoiceRequest
from documents.models import Document
from documents.services import scan_cleared
from knowledge.models import Subject, Topic, published_contents, visible_topic_ids


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def resolve_sources(user, payload):
    entries, subjects, topic_ids = [], set(), set()
    visible = visible_topic_ids()

    def add(kind, resource_id, title, text, group, **metadata):
        if not text.strip():
            return
        entries.append({'id': f'S{len(entries) + 1}', 'kind': kind, 'resource_id': str(resource_id) if resource_id else None,
                        'title': title, 'group': group, 'text': text, **metadata})
        if len(entries) > 200 or sum(len(row['text']) for row in entries) > settings.NOTES_MAX_SOURCE_CHARS:
            raise ValidationError('Sources exceed the notes limit. Select a smaller chapter or document page range.')

    for index, source in enumerate(payload['sources']):
        kind, group = source['kind'], f'input_{index + 1}'
        if kind == 'text':
            add(kind, None, source.get('title') or 'Provided text', source['text'], group)
        elif kind in ['topic', 'chapter']:
            topic = get_object_or_404(Topic, pk=source['id'], pk__in=visible)
            subjects.add(topic.subject_id)
            selected = {topic.pk}
            if kind == 'chapter':
                if topic.node_type != 'chapter':
                    raise ValidationError('Select a chapter node for chapter summaries.')
                remaining = dict(Topic.objects.filter(pk__in=visible).values_list('pk', 'parent_id'))
                while True:
                    descendants = {key for key, parent in remaining.items() if parent in selected}
                    if descendants.issubset(selected):
                        break
                    selected.update(descendants)
            rows = published_contents().filter(topic_id__in=selected).order_by('topic__position', 'topic_id', 'id')
            found = False
            for content in rows:
                found = True
                version = content.active_version
                topic_ids.add(content.topic_id)
                text = json.dumps({'explanation': version.explanation, 'definitions': version.definitions, 'formulas': version.formulas, 'code_examples': version.code_examples}, ensure_ascii=False)
                add('content', content.pk, version.title, text, group, version_id=str(version.pk), topic_id=str(content.topic_id), references=version.sources)
            if not found:
                raise ValidationError('Selected topic/chapter has no available reviewed content.')
        elif kind == 'document':
            doc = get_object_or_404(Document, pk=source['id'], owner=user)
            if doc.state != 'completed' or not scan_cleared(doc):
                raise ValidationError('Document must finish processing and pass scanning before generating notes.')
            if doc.subject_id:
                subjects.add(doc.subject_id)
            start = source.get('page_from', 1)
            end = source.get('page_to', doc.page_count)
            if not start <= end <= doc.page_count:
                raise ValidationError('Document page selection is outside the available page range.')
            chunks = doc.chunks.filter(generation=doc.generation, page__gte=start, page__lte=end).order_by('position')
            found = False
            for chunk in chunks:
                found = True
                add(kind, doc.pk, doc.name, chunk.text, group, page=chunk.page, generation=str(doc.generation), chunk_id=str(chunk.pk))
            if not found:
                raise ValidationError('Selected document pages have no extracted text.')
        elif kind == 'lecture':
            recording = get_object_or_404(VoiceRequest, owner=user, request_id=source['id'], kind='transcription', state='completed')
            add(kind, recording.request_id, source.get('title') or 'Lecture transcript', source.get('text', recording.text), group,
                transcription_hash=recording.input_hash, edited_transcript='text' in source)
    selected_subject = payload.get('subject')
    if selected_subject:
        subject = get_object_or_404(Subject, pk=selected_subject, is_active=True)
        if subjects - {subject.pk}:
            raise ValidationError('Sources must match the selected subject.')
    elif len(subjects) == 1:
        subject = get_object_or_404(Subject, pk=next(iter(subjects)), is_active=True)
    elif len(subjects) > 1:
        raise ValidationError('Choose sources from one subject per note.')
    else:
        subject = None
    if not entries:
        raise ValidationError('Provide at least one nonempty source.')
    personalization = {}
    if payload['style'] in ['personalized', 'revision', 'exam']:
        from reporting.analytics import progress
        personalization = {'level': payload['level'], 'learning_goal': user.profile.learning_goal,
                           'weak_topics': progress(user, subject)['weak_topics']}
    snapshot = {'entries': entries, 'subject': str(subject.pk) if subject else None,
                'topic': str(next(iter(topic_ids))) if len(topic_ids) == 1 else None, 'personalization': personalization}
    return snapshot, subject
