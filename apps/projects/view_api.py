from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from rest_framework import status
from rest_framework.exceptions import APIException
from rest_framework.generics import GenericAPIView
from rest_framework.mixins import ListModelMixin
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response

from . import services
from .serializers import ProjectCreateSerializer, ProjectSerializer, ProjectUpdateSerializer


class ProjectRevisionConflict(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_code = "project_revision_conflict"
    default_detail = "The project changed. Reload its settings before saving."


class ProjectPagination(PageNumberPagination):
    page_size = 24


@method_decorator(never_cache, name="dispatch")
class ProjectAPI(GenericAPIView):
    serializer_class = ProjectSerializer
    lookup_url_kwarg = "project_id"

    def get_queryset(self):
        return services.owned_projects(self.request.user)


class ProjectListAPI(ListModelMixin, ProjectAPI):
    pagination_class = ProjectPagination

    def get_queryset(self):
        return super().get_queryset().order_by("-updated_at", "id")

    def get(self, request):
        return self.list(request)

    def post(self, request):
        serializer = ProjectCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = dict(serializer.validated_data)
        settings_data = values.pop("settings", None)
        target_url = values.pop("target_url")
        project = services.create_project(
            request.user, project_data=values, target_url=target_url, settings_data=settings_data
        )
        return Response(self.get_serializer(project).data, status=status.HTTP_201_CREATED)


class ProjectDetailAPI(ProjectAPI):
    def get(self, request, project_id):
        return Response(self.get_serializer(self.get_object()).data)

    def patch(self, request, project_id):
        project = self.get_object()
        serializer = ProjectUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        values = dict(serializer.validated_data)
        target_url = values.pop("target_url", None)
        settings_data = values.pop("settings", None)
        expected_revision = values.pop("revision", None)
        try:
            project = services.update_project(
                request.user, project.pk, project_data=values, target_url=target_url,
                settings_data=settings_data, expected_revision=expected_revision,
            )
        except services.ProjectChanged as error:
            raise ProjectRevisionConflict from error
        return Response(self.get_serializer(project).data)

    def delete(self, request, project_id):
        services.delete_project(request.user, project_id)
        return Response(status=status.HTTP_204_NO_CONTENT)


class ProjectOpenAPI(ProjectAPI):
    def post(self, request, project_id):
        project = services.open_project(request.user, project_id)
        return Response(self.get_serializer(project).data)
