import json
from pathlib import PurePath

from django import forms

from apps.projects.validators import validate_website_url


class FolderInput(forms.FileInput):
    allow_multiple_selected = True


class ProjectImportForm(forms.Form):
    archive = forms.FileField(label="Project ZIP", required=False)
    folder = forms.Field(
        label="Project folder", required=False, widget=FolderInput(attrs={"webkitdirectory": True}),
    )
    paths = forms.JSONField(required=False, widget=forms.HiddenInput)
    name = forms.CharField(label="Project name", required=False, max_length=120)
    target_url = forms.URLField(
        label="Website URL", required=False, max_length=2048, assume_scheme="https",
        validators=[validate_website_url],
        help_text="Add the URL of the application when it is available.",
    )

    def clean(self):
        values = super().clean()
        archive = values.get("archive")
        folder = values.get("folder") or []
        paths = values.get("paths")
        if archive and folder:
            raise forms.ValidationError("Choose either a project folder or a ZIP archive.")
        if not archive and not folder and not self.errors:
            raise forms.ValidationError("Choose a project folder or a ZIP archive.")
        if folder:
            manifest = self.files.get("path_manifest")
            if manifest is not None:
                try:
                    paths = json.load(manifest)
                except (ValueError, RecursionError):
                    paths = None
            if not isinstance(paths, list) or len(paths) != len(folder):
                self.add_error("folder", "The folder file list is incomplete or invalid.")
            else:
                values["paths"] = paths
        if not values.get("name"):
            values["name"] = (PurePath(archive.name).stem.strip()[:120] if archive else "") or "Imported project"
        return values
