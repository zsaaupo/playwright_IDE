from django import forms

from .models import Project, ProjectSettings
from .validators import validate_website_url


class ProjectForm(forms.ModelForm):
    target_url = forms.URLField(
        label="Website URL",
        max_length=2048,
        assume_scheme="https",
        validators=[validate_website_url],
        help_text="Enter the URL of a website you are authorized to test.",
    )

    class Meta:
        model = Project
        fields = ("name", "target_url", "description")
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}


class ProjectUpdateForm(ProjectForm):
    revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)


class ProjectSettingsForm(forms.ModelForm):
    class Meta:
        model = ProjectSettings
        fields = ProjectSettings.CONFIG_FIELDS
