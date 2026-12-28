from django.conf import settings
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.paginator import Paginator
from django.shortcuts import redirect
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.generic import TemplateView

from apps.terminal.access import local_http_request, terminal_allowed

from . import services
from .forms import ProjectForm, ProjectSettingsForm, ProjectUpdateForm


@method_decorator(never_cache, name="dispatch")
class ProjectDashboard(LoginRequiredMixin, TemplateView):
    template_name = "projects/dashboard.html"

    def get_context_data(self, **kwargs):
        projects = services.owned_projects(self.request.user)
        recent = projects.filter(last_opened_at__isnull=False).order_by("-last_opened_at", "id")[:5]
        page = Paginator(projects.order_by("-updated_at", "id"), 24).get_page(
            self.request.GET.get("page")
        )
        return super().get_context_data(**kwargs, recent_projects=recent, page=page)


@method_decorator(never_cache, name="dispatch")
class ProjectDetail(LoginRequiredMixin, TemplateView):
    template_name = "projects/detail.html"

    def get_context_data(self, **kwargs):
        project = services.owned_project(self.request.user, self.kwargs["project_id"])
        return super().get_context_data(**kwargs, project=project)


class ProjectWorkspace(ProjectDetail):
    template_name = "projects/workspace.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["local_terminal"] = local_http_request(self.request) and terminal_allowed(self.request.user)
        context["terminal_backend"] = settings.TERMINAL_BACKEND
        return context


@method_decorator(never_cache, name="dispatch")
class ProjectEditor(LoginRequiredMixin, TemplateView):
    template_name = "projects/editor.html"

    def get_project(self):
        project_id = self.kwargs.get("project_id")
        if project_id is not None:
            return services.owned_project(self.request.user, project_id)
        return None

    def editor_context(self, project, data=None):
        if project is None:
            form = ProjectForm(data)
            settings_form = ProjectSettingsForm(data, prefix="settings")
        else:
            form = ProjectUpdateForm(
                data,
                instance=project,
                initial={"target_url": project.target.url, "revision": project.revision},
            )
            if not project.target.url:
                form.fields["target_url"].required = False
            settings_form = ProjectSettingsForm(data, instance=project.settings, prefix="settings")
        return self.get_context_data(project=project, form=form, settings_form=settings_form)

    def get(self, request, *args, **kwargs):
        return self.render_to_response(self.editor_context(self.get_project()))

    def post(self, request, *args, **kwargs):
        project = self.get_project()
        context = self.editor_context(project, request.POST)
        form = context["form"]
        settings_form = context["settings_form"]
        project_valid = form.is_valid()
        settings_valid = settings_form.is_valid()
        if not (project_valid and settings_valid):
            return self.render_to_response(context, status=400)

        values = form.cleaned_data
        changes = {
            "project_data": {"name": values["name"], "description": values["description"]},
            "target_url": values["target_url"],
            "settings_data": settings_form.cleaned_data,
        }
        if project is None:
            project = services.create_project(request.user, **changes)
            messages.success(request, "Project created.")
        else:
            try:
                project = services.update_project(
                    request.user, project.pk, expected_revision=values["revision"], **changes
                )
            except services.ProjectChanged:
                context["revision_conflict"] = True
                return self.render_to_response(context, status=409)
            messages.success(request, "Project settings saved.")
        return redirect("projects:detail", project_id=project.pk)


@method_decorator(never_cache, name="dispatch")
class ProjectOpen(LoginRequiredMixin, View):
    def post(self, request, project_id):
        project = services.open_project(request.user, project_id)
        destination = "workspace" if request.POST.get("destination") == "workspace" else "detail"
        return redirect(f"projects:{destination}", project_id=project.pk)


class ProjectDelete(ProjectDetail):
    template_name = "projects/confirm_delete.html"

    def post(self, request, project_id):
        services.delete_project(request.user, project_id)
        messages.success(request, "Project deleted.")
        return redirect("projects:dashboard")
