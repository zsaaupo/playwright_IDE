from django import forms

from .models import User, UserPreference


def password_field(label, autocomplete):
    return forms.CharField(
        label=label, strip=False, max_length=1024,
        widget=forms.PasswordInput(attrs={"autocomplete": autocomplete}),
    )


class EmailForm(forms.Form):
    email = forms.EmailField(
        label="Email address", max_length=254,
        widget=forms.EmailInput(attrs={"autocomplete": "email", "autocapitalize": "none"}),
    )

    def clean_email(self):
        return User.objects.normalize_email(self.cleaned_data["email"])


class SignupForm(EmailForm):
    password = password_field("Password", "new-password")
    password.help_text = "Use at least 12 characters."


class LoginForm(EmailForm):
    password = password_field("Password", "current-password")


class CodeForm(EmailForm):
    code = forms.RegexField(
        label="Six-digit code", regex=r"\A[0-9]{6}\Z", min_length=6, max_length=6,
        widget=forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "one-time-code"}),
        error_messages={"invalid": "Enter the six digits from your email."},
    )


class ResetPasswordForm(CodeForm):
    new_password = password_field("New password", "new-password")
    new_password.help_text = "Use at least 12 characters."


class ChangePasswordForm(forms.Form):
    current_password = password_field("Current password", "current-password")
    new_password = password_field("New password", "new-password")
    new_password.help_text = "Use at least 12 characters."


class ProfileForm(forms.Form):
    first_name = forms.CharField(max_length=150, required=False)
    last_name = forms.CharField(max_length=150, required=False)
    theme = forms.ChoiceField(choices=UserPreference.Theme.choices)
