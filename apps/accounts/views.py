from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.shortcuts import redirect
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST
from django.views.generic import FormView, TemplateView
from rest_framework.throttling import ScopedRateThrottle

from .forms import ProfileForm
from .models import UserPreference
from .services.accounts import PENDING_SIGNUP, logout_account, update_profile


@method_decorator(never_cache, name="dispatch")
class AccountFlowView(FormView):
    template_name = "accounts/form.html"
    flow = None

    def dispatch(self, request, *args, **kwargs):
        if self.flow.protected and not request.user.is_authenticated:
            return redirect("accounts:login")
        return super().dispatch(request, *args, **kwargs)

    def get_form_class(self):
        return self.flow.form

    def get_context_data(self, **kwargs):
        return super().get_context_data(**kwargs, flow=self.flow)

    def get_initial(self):
        initial = super().get_initial()
        if self.flow.prefill_signup_email:
            email = self.request.session.get(PENDING_SIGNUP, {}).get("email")
            if email:
                initial["email"] = email
        return initial

    def post(self, request, *args, **kwargs):
        self.throttle_scope = self.flow.throttle_scope
        throttle = ScopedRateThrottle()
        if not throttle.allow_request(request, self):
            form = self.get_form()
            form.add_error(None, "Too many requests. Wait a moment and try again.")
            response = self.form_invalid(form)
            response.status_code = 429
            wait = throttle.wait()
            if wait is not None:
                response["Retry-After"] = str(max(1, int(wait + 0.999)))
            return response
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        try:
            self.flow.submit(self.request, **form.cleaned_data)
        except ValidationError as error:
            form.add_error(None, error)
            return self.form_invalid(form)
        if self.flow.message:
            messages.success(self.request, self.flow.message)
        return redirect(f"accounts:{self.flow.destination}")


@method_decorator([login_required, never_cache], name="dispatch")
class ProfileView(FormView):
    form_class = ProfileForm
    template_name = "accounts/profile.html"

    def get_initial(self):
        user = self.request.user
        preference = getattr(user, "preferences", None)
        return {
            "first_name": user.first_name,
            "last_name": user.last_name,
            "theme": preference.theme if preference else UserPreference.Theme.SYSTEM,
        }

    def form_valid(self, form):
        update_profile(self.request.user, **form.cleaned_data)
        messages.success(self.request, "Your profile was updated.")
        return redirect("accounts:profile")


@method_decorator([login_required, never_cache], name="dispatch")
class WorkspaceView(TemplateView):
    template_name = "accounts/workspace.html"


@require_POST
def logout_view(request):
    logout_account(request)
    return redirect("accounts:login")
