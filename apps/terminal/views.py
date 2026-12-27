from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.projects.services import owned_project

from .access import issue_ticket, local_http_request, native_terminal_allowed


@method_decorator(never_cache, name="dispatch")
class LocalTerminalTicketAPI(APIView):
    def post(self, request, project_id):
        if not native_terminal_allowed(request.user) or not local_http_request(request):
            raise PermissionDenied("The local terminal is unavailable for this account or connection.")
        project = owned_project(request.user, project_id)
        return Response({"ticket": issue_ticket(request.user.pk, project.pk, request.session.session_key)})
