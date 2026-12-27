from django.urls import path

from . import flows, views

app_name = "accounts"

urlpatterns = [
    path("", views.WorkspaceView.as_view(), name="workspace"),
    path("login/", views.AccountFlowView.as_view(flow=flows.LOGIN), name="login"),
    path("signup/", views.AccountFlowView.as_view(flow=flows.SIGNUP), name="signup"),
    path("verify-otp/", views.AccountFlowView.as_view(flow=flows.VERIFY), name="verify-otp"),
    path("resend-otp/", views.AccountFlowView.as_view(flow=flows.RESEND), name="resend-otp"),
    path("forgot-password/", views.AccountFlowView.as_view(flow=flows.FORGOT), name="forgot-password"),
    path("reset-password/", views.AccountFlowView.as_view(flow=flows.RESET), name="reset-password"),
    path("change-password/", views.AccountFlowView.as_view(flow=flows.CHANGE), name="change-password"),
    path("profile/", views.ProfileView.as_view(), name="profile"),
    path("logout/", views.logout_view, name="logout"),
]
