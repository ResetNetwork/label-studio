import pytest
from data_import.models import FileUpload
from data_manager.models import View
from django.core.files.base import ContentFile
from io_storages.redis.models import RedisExportStorage, RedisImportStorage
from organizations.tests.factories import OrganizationFactory
from projects.tests.factories import ProjectFactory
from rest_framework.test import APIClient
from tasks.models import Annotation, AnnotationDraft, Prediction, Task
from tasks.tests.factories import AnnotationFactory, PredictionFactory, TaskFactory

pytestmark = pytest.mark.django_db

RESULT = [{'from_name': 'c', 'to_name': 't', 'type': 'choices', 'value': {'choices': ['private']}}]


class Records:
    def __init__(self, organization):
        self.user = organization.created_by
        self.project = ProjectFactory(organization=organization, created_by=self.user)
        self.task = TaskFactory(project=self.project)
        self.annotation = AnnotationFactory(
            task=self.task, project=self.project, completed_by=self.user, result=RESULT
        )
        self.draft = AnnotationDraft.objects.create(task=self.task, user=self.user, result=RESULT)
        self.prediction = PredictionFactory(task=self.task, project=self.project)
        self.upload = FileUpload.objects.create(
            project=self.project, user=self.user, file=ContentFile(b'private', name='private.txt')
        )


@pytest.fixture
def private(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    return Records(OrganizationFactory())


@pytest.fixture
def own(private):
    return Records(OrganizationFactory())


@pytest.fixture
def client(own):
    client = APIClient()
    client.force_authenticate(own.user)
    return client


def counts():
    return [model.objects.count() for model in (Annotation, AnnotationDraft, FileUpload, Prediction, Task, View)]


@pytest.mark.parametrize(
    'method, url, data',
    [
        ('get', '/api/annotations/{annotation}/', None),
        ('patch', '/api/annotations/{annotation}/', {'result': []}),
        ('put', '/api/annotations/{annotation}/', {'result': []}),
        ('delete', '/api/annotations/{annotation}/', None),
        ('post', '/api/annotations/{annotation}/convert-to-draft', {}),
        ('get', '/api/tasks/{task}/annotations/', None),
        ('post', '/api/tasks/{task}/annotations/', {'result': []}),
        ('get', '/api/drafts/{draft}/', None),
        ('patch', '/api/drafts/{draft}/', {'result': []}),
        ('delete', '/api/drafts/{draft}/', None),
        ('get', '/api/tasks/{task}/drafts', None),
        ('post', '/api/tasks/{task}/drafts', {'result': []}),
        ('get', '/api/tasks/{task}/annotations/{annotation}/drafts', None),
        ('post', '/api/tasks/{task}/annotations/{annotation}/drafts', {'result': []}),
        ('get', '/api/import/file-upload/{upload}', None),
        ('delete', '/api/import/file-upload/{upload}', None),
        ('get', '/api/dm/actions/?project={project}', None),
        ('post', '/api/dm/actions/?project={project}&id=predictions_to_annotations', {}),
        ('post', '/api/dm/views/', {'project': '{project}', 'data': {}}),
        ('post', '/api/predictions/', {'task': '{task}', 'project': '{project}', 'result': []}),
        ('post', '/api/tasks/', {'project': '{project}', 'data': {'text': 'added'}}),
        ('post', '/api/labels/', [{'project': '{project}', 'from_name': 'c', 'title': 'x', 'value': ['x']}]),
    ],
)
def test_outsider_is_refused(client, private, method, url, data):
    ids = {name: getattr(private, name).id for name in ('project', 'task', 'annotation', 'draft', 'upload')}

    def fill(value):
        if isinstance(value, dict):
            return {key: fill(item) for key, item in value.items()}
        if isinstance(value, list):
            return [fill(item) for item in value]
        return value.format(**ids) if isinstance(value, str) else value

    before = counts()
    response = getattr(client, method)(fill(url), fill(data), format='json' if data is not None else None)

    assert response.status_code in (403, 404)
    assert counts() == before
    private.annotation.refresh_from_db()
    private.draft.refresh_from_db()
    assert private.annotation.result == RESULT
    assert private.draft.result == RESULT


@pytest.mark.parametrize('kind', ['annotation', 'draft', 'prediction'])
@pytest.mark.parametrize('reference', ['task', 'project', 'annotation'])
def test_records_cannot_be_moved_to_another_organization(client, own, private, kind, reference):
    record = getattr(own, kind)
    if not hasattr(record, reference):
        pytest.skip(f'{kind} has no {reference}')
    before = getattr(record, f'{reference}_id')

    response = client.patch(f'/api/{kind}s/{record.id}/', {reference: getattr(private, reference).id}, format='json')

    assert response.status_code == 403
    record.refresh_from_db()
    assert getattr(record, f'{reference}_id') == before


def test_draft_annotation_must_belong_to_the_task(client, own, private):
    response = client.post(
        f'/api/tasks/{own.task.id}/annotations/{private.annotation.id}/drafts', {'result': []}, format='json'
    )

    assert response.status_code == 404


@pytest.mark.parametrize('kind, model', [('', RedisImportStorage), ('/export', RedisExportStorage)])
def test_storage_cannot_reference_another_organization(client, own, private, monkeypatch, kind, model):
    monkeypatch.setattr(model, 'validate_connection', lambda *args, **kwargs: None)
    storage = model.objects.create(project=own.project)
    slash = '' if kind else '/'

    created = client.post(f'/api/storages{kind}/redis{slash}', {'project': private.project.id}, format='json')
    moved = client.patch(f'/api/storages{kind}/redis/{storage.id}', {'project': private.project.id}, format='json')
    validated = client.post(
        f'/api/storages{kind}/redis/validate', {'id': storage.id, 'project': private.project.id}, format='json'
    )

    assert [created.status_code, moved.status_code, validated.status_code] == [403, 403, 403]
    assert not model.objects.filter(project=private.project).exists()


def test_member_keeps_access_while_another_organization_is_active(client, own, private):
    private.project.organization.add_user(own.user)

    responses = [
        client.get(f'/api/annotations/{private.annotation.id}/'),
        client.patch(f'/api/annotations/{private.annotation.id}/', {'result': []}, format='json'),
        client.post(f'/api/tasks/{private.task.id}/annotations/', {'result': RESULT}, format='json'),
        client.post(f'/api/tasks/{private.task.id}/drafts', {'result': RESULT}, format='json'),
        client.post(
            f'/api/tasks/{private.task.id}/annotations/{private.annotation.id}/drafts',
            {'result': RESULT},
            format='json',
        ),
        client.patch(f'/api/drafts/{private.draft.id}/', {'result': []}, format='json'),
        client.post('/api/dm/views/', {'project': private.project.id, 'data': {}}, format='json'),
    ]

    assert [response.status_code for response in responses] == [200, 200, 201, 201, 201, 200, 201]


def test_removed_member_loses_access(client, own, private):
    private.project.organization.add_user(own.user)
    own.user.om_through.get(organization=private.project.organization).soft_delete()

    assert client.get(f'/api/annotations/{private.annotation.id}/').status_code == 403
    assert client.get(f'/api/tasks/{private.task.id}/drafts').status_code == 403
