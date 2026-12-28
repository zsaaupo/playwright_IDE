import asyncio
import errno
from contextlib import contextmanager

from django.conf import settings
from django.core.handlers.asgi import ASGIRequest
from django.db import transaction
from django.http import FileResponse
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from rest_framework import serializers
from rest_framework.exceptions import APIException
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.projects.services import owned_project

from .storage import Workspace, WorkspaceProblem, provision_workspace


class FileAPIError(APIException):
    def __init__(self, code, message, status):
        self.status_code = status
        super().__init__(message, code)


class EntryPath(serializers.Serializer):
    path = serializers.CharField(trim_whitespace=False)


class FolderPath(EntryPath):
    path = serializers.CharField(trim_whitespace=False, allow_blank=True, default="")
    cursor = serializers.CharField(trim_whitespace=False, allow_blank=True, default="")


class NewEntry(EntryPath):
    kind = serializers.ChoiceField(choices=("file", "folder"))


class MoveEntry(EntryPath):
    destination = serializers.CharField(trim_whitespace=False)


class ContentPath(EntryPath):
    raw = serializers.BooleanField(default=False)
    binary = serializers.BooleanField(default=False)


class EditRevision(EntryPath):
    revision = serializers.RegexField(r"\A[0-9a-f]{64}\Z", trim_whitespace=False)


class EditFile(EditRevision):
    content = serializers.CharField(
        max_length=settings.WORKSPACE_MAX_FILE_BYTES, allow_blank=True, trim_whitespace=False
    )


class UploadedEdit(EditRevision):
    file = serializers.FileField(allow_empty_file=True)
    binary = serializers.BooleanField(default=False)


class SearchQuery(serializers.Serializer):
    query = serializers.CharField(max_length=120)


def validated(serializer_class, data):
    serializer = serializer_class(data=data)
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data


@contextmanager
def project_workspace(user, project_id, *, explorer=True):
    with transaction.atomic():
        project = owned_project(user, project_id, lock=True)
        try:
            root = provision_workspace(project.owner_id, project.pk)
            yield Workspace(root, explorer=explorer)
        except WorkspaceProblem as error:
            raise FileAPIError(error.code, str(error), error.status) from error
        except FileNotFoundError as error:
            raise FileAPIError("entry_not_found", "The workspace entry no longer exists.", 404) from error
        except FileExistsError as error:
            raise FileAPIError("entry_exists", "An entry with this name already exists.", 409) from error
        except OSError as error:
            if error.errno == errno.ENOSPC:
                raise FileAPIError("storage_full", "There is not enough disk space to save this file.", 507) from error
            raise FileAPIError("storage_unavailable", "Workspace storage is unavailable. Refresh and try again.", 503) from error


@method_decorator(never_cache, name="dispatch")
class PrivateWorkspaceAPI(APIView):
    pass


class FileListAPI(PrivateWorkspaceAPI):
    def get(self, request, project_id):
        query = validated(FolderPath, request.query_params)
        with project_workspace(request.user, project_id) as workspace:
            return Response(workspace.list_folder(query["path"], cursor=query["cursor"]))

    def post(self, request, project_id):
        data = validated(NewEntry, request.data)
        with project_workspace(request.user, project_id) as workspace:
            return Response(workspace.create(data["path"], data["kind"]), status=201)

    def delete(self, request, project_id):
        data = validated(EntryPath, request.data)
        with project_workspace(request.user, project_id) as workspace:
            workspace.delete(data["path"])
        return Response(status=204)


class FileContentAPI(PrivateWorkspaceAPI):
    def get(self, request, project_id):
        query = validated(ContentPath, request.query_params)
        if query["raw"] or query["binary"]:
            return self.raw_response(request, project_id, query["path"], binary=query["binary"])
        with project_workspace(request.user, project_id) as workspace:
            return Response(workspace.read_text(query["path"]))

    def raw_response(self, request, project_id, relative, *, binary=False):
        stream = None
        try:
            with project_workspace(request.user, project_id) as workspace:
                path, stream, revision = workspace.open_for_edit(relative, binary=binary)
            content_type = "application/octet-stream" if binary else "text/plain; charset=utf-8"
            response = file_response(request, stream, path.name, content_type)
            response["X-Workspace-Revision"] = revision
            response["X-Content-Type-Options"] = "nosniff"
            return response
        except BaseException:
            if stream is not None:
                stream.close()
            raise

    def put(self, request, project_id):
        upload = "file" in request.FILES
        data = validated(UploadedEdit if upload else EditFile, request.data)
        with project_workspace(request.user, project_id) as workspace:
            if upload:
                return Response(workspace.save_uploaded_file(
                    data["path"], data["file"], data["revision"], binary=data["binary"],
                ))
            return Response(workspace.save(data["path"], data["content"], data["revision"]))


class FileMoveAPI(PrivateWorkspaceAPI):
    def post(self, request, project_id):
        data = validated(MoveEntry, request.data)
        with project_workspace(request.user, project_id) as workspace:
            return Response(workspace.move(data["path"], data["destination"]))


class FileEditorContextAPI(PrivateWorkspaceAPI):
    def get(self, request, project_id):
        with project_workspace(request.user, project_id, explorer=False) as workspace:
            return Response(workspace.editor_context())


class FileSearchAPI(PrivateWorkspaceAPI):
    def get(self, request, project_id):
        query = validated(SearchQuery, request.query_params)
        with project_workspace(request.user, project_id) as workspace:
            return Response(workspace.search(query["query"]))


async def download_chunks(stream):
    while chunk := await asyncio.to_thread(stream.read, 256 * 1024):
        yield chunk


def file_response(request, stream, filename, content_type):
    response = FileResponse(stream, as_attachment=True, filename=filename, content_type=content_type)
    if isinstance(request._request, ASGIRequest):
        response.streaming_content = download_chunks(stream)
    return response


class FileDownloadAPI(PrivateWorkspaceAPI):
    def get(self, request, project_id):
        query = validated(EntryPath, request.query_params)
        stream = None
        try:
            with project_workspace(request.user, project_id) as workspace:
                path, stream = workspace.open_file(query["path"])
            return file_response(request, stream, path.name, "application/octet-stream")
        except BaseException:
            if stream is not None:
                stream.close()
            raise
