from django.urls import path

from . import flows, view_api

app_name = "accounts_api"

urlpatterns = [
    path("signup/", view_api.AccountActionAPI.as_view(flow=flows.SIGNUP), name="signup"),
    path("verify-otp/", view_api.AccountActionAPI.as_view(flow=flows.VERIFY), name="verify-otp"),
    path("resend-otp/", view_api.AccountActionAPI.as_view(flow=flows.RESEND), name="resend-otp"),
    path("login/", view_api.AccountActionAPI.as_view(flow=flows.LOGIN), name="login"),
    path("logout/", view_api.LogoutAPI.as_view(), name="logout"),
    path("forgot-password/", view_api.AccountActionAPI.as_view(flow=flows.FORGOT), name="forgot-password"),
    path("reset-password/", view_api.AccountActionAPI.as_view(flow=flows.RESET), name="reset-password"),
    path("me/", view_api.CurrentUserAPI.as_view(), name="me"),
    path("profile/", view_api.ProfileAPI.as_view(), name="profile"),
    path("change-password/", view_api.AccountActionAPI.as_view(flow=flows.CHANGE), name="change-password"),
]
