from django.urls import path

from . import view_api

app_name = "workspace_files"

urlpatterns = [
    path("", view_api.FileListAPI.as_view(), name="entries"),
    path("content/", view_api.FileContentAPI.as_view(), name="content"),
    path("editor-context/", view_api.FileEditorContextAPI.as_view(), name="editor-context"),
    path("move/", view_api.FileMoveAPI.as_view(), name="move"),
    path("search/", view_api.FileSearchAPI.as_view(), name="search"),
    path("download/", view_api.FileDownloadAPI.as_view(), name="download"),
]
