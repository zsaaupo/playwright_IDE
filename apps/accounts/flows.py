from dataclasses import dataclass
from typing import Callable

from django import forms

from . import forms as account_forms
from .services import accounts


@dataclass(frozen=True)
class AccountFlow:
    form: type[forms.Form]
    submit: Callable
    title: str
    button: str
    message: str
    destination: str
    throttle_scope: str
    status: int = 200
    protected: bool = False
    prefill_signup_email: bool = False
    links: tuple = ()


LOGIN = AccountFlow(
    account_forms.LoginForm, accounts.login_account, "Sign in", "Sign in",
    "", "workspace", "auth-login",
    links=(("forgot-password", "Forgot password?"), ("signup", "Create account")),
)
SIGNUP = AccountFlow(
    account_forms.SignupForm, accounts.signup, "Create your account", "Send verification code",
    "If this email can be registered, a verification code will arrive shortly.",
    "verify-otp", "auth-signup", status=202, links=(("login", "Sign in"),),
)
VERIFY = AccountFlow(
    account_forms.CodeForm, accounts.verify_otp, "Verify your email", "Verify email",
    "Your email is verified. You can sign in.", "login", "auth-otp", prefill_signup_email=True,
    links=(("resend-otp", "Request another code"), ("signup", "Start registration again")),
)
RESEND = AccountFlow(
    account_forms.EmailForm, accounts.resend_otp, "Resend verification code", "Send code",
    "If a new verification code can be issued, it will arrive shortly.",
    "verify-otp", "auth-recovery", status=202, prefill_signup_email=True,
    links=(("verify-otp", "Enter verification code"),),
)
FORGOT = AccountFlow(
    account_forms.EmailForm, accounts.forgot_password, "Recover your account", "Send reset code",
    "If this email belongs to an active account, a reset code will arrive shortly.",
    "reset-password", "auth-recovery", status=202,
    links=(("reset-password", "Enter reset code"), ("login", "Sign in")),
)
RESET = AccountFlow(
    account_forms.ResetPasswordForm, accounts.reset_password, "Reset your password", "Reset password",
    "Your password was reset. Sign in with your new password.", "login", "auth-otp",
    links=(("forgot-password", "Request another reset code"), ("login", "Sign in")),
)
CHANGE = AccountFlow(
    account_forms.ChangePasswordForm, accounts.change_password, "Change your password", "Save password",
    "Your password was updated.", "profile", "auth-password", protected=True,
    links=(("profile", "Back to profile"),),
)
