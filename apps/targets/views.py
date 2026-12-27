import errno

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.generic import FormView
from rest_framework import serializers, status
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.files.storage import WorkspaceProblem
from apps.files.view_api import FileAPIError
from apps.projects.serializers import ProjectSerializer

from .forms import ProjectImportForm
from .services import import_workspace


def import_project(user, fields):
    try:
        return import_workspace(
            user, archive=fields["archive"], folder=fields["folder"], paths=fields["paths"],
            project_data={"name": fields["name"]}, target_url=fields["target_url"],
        )
    except OSError as error:
        if error.errno == errno.ENOSPC:
            raise WorkspaceProblem("storage_full", "There is not enough disk space to import the project.", 507) from error
        raise WorkspaceProblem("storage_unavailable", "The project workspace could not be saved.", 503) from error


@method_decorator(never_cache, name="dispatch")
class ProjectImport(LoginRequiredMixin, FormView):
    form_class = ProjectImportForm
    template_name = "projects/import.html"

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and (not request.user.is_active or not request.user.email_verified_at):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        try:
            project, profile = import_project(self.request.user, form.cleaned_data)
        except WorkspaceProblem as error:
            form.add_error("archive" if form.cleaned_data["archive"] else "folder", str(error))
            return self.render_to_response(self.get_context_data(form=form), status=error.status)
        summary = f"Imported {profile['files']} files into {project.name}."
        if profile["framework"] != "Unknown":
            summary += f" Detected {profile['framework']}."
        messages.success(self.request, summary)
        return redirect("projects:workspace", project_id=project.pk)


@method_decorator(never_cache, name="dispatch")
class ProjectImportAPI(APIView):
    parser_classes = [MultiPartParser]

    def post(self, request):
        form = ProjectImportForm(request.data, request.FILES)
        if not form.is_valid():
            raise serializers.ValidationError(form.errors)
        try:
            project, profile = import_project(request.user, form.cleaned_data)
        except WorkspaceProblem as error:
            raise FileAPIError(error.code, str(error), error.status) from error
        return Response({"project": ProjectSerializer(project).data, "source": profile}, status=status.HTTP_201_CREATED)
