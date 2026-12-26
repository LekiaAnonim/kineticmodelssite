"""A small URLconf for the middleware tests, so they do not depend on the data views."""

from django.contrib import admin
from django.contrib.auth.models import User
from django.http import HttpResponse
from django.template import engines
from django.urls import include, path
from django.views.generic import ListView
from rest_framework.response import Response
from rest_framework.views import APIView


def page(request, **kwargs):
    return HttpResponse("<p>page</p>")


def model_download(request, pk, format):
    response = HttpResponse("data", content_type="application/zip")
    response["Content-Disposition"] = f'attachment; filename="model_{pk}.zip"'
    return response


def dataset_export(request, pk):
    response = HttpResponse("a: 1", content_type="application/x-yaml")
    response["Content-Disposition"] = 'attachment; filename="dataset.yaml"'
    return response


def log_download(request):
    response = HttpResponse("log", content_type="text/plain")
    response["Content-Disposition"] = "attachment; filename=run_1_log.txt"
    return response


def drawing(request, pk):
    return HttpResponse(b"\x89PNG", content_type="image/png")


def polled(request):
    return HttpResponse("{}", content_type="application/json")


def broken(request):
    raise RuntimeError("boom")


class UserList(ListView):
    """A paginated list page, like the site's search pages."""

    model = User
    paginate_by = 2

    def get_queryset(self):
        users = User.objects.order_by("username")
        query = self.request.GET.get("q", "").strip()
        return users.filter(username__icontains=query) if query else users

    def get_template_names(self):
        return engines["django"].from_string("{{ page_obj.number }}")


class ThingList(APIView):
    """An API list endpoint with the paginated response shape of the site's API."""

    def get(self, request):
        count = 0 if request.query_params.get("search") == "nothing" else 3
        return Response({"count": count, "next": None, "previous": None, "results": []})


class ThingDetail(APIView):
    def get(self, request, pk):
        return Response({"id": pk})


urlpatterns = [
    path("", page, name="home"),
    path("species/<int:pk>", page, name="species-detail"),
    path("people/", UserList.as_view(), name="kinetic-model-list"),
    path(
        "kineticmodel/<int:pk>/download/<str:format>", model_download, name="kinetic-model-download"
    ),
    path("dataset/<int:pk>/export/", dataset_export, name="dataset-export"),
    path("log/", log_download, name="log"),
    path("drawstructure/<int:pk>", drawing, name="draw-structure"),
    path("picture/<int:pk>", drawing, name="picture"),
    path("polled/", polled, name="polled"),
    path("broken/", broken, name="broken"),
    path("api/thing/", ThingList.as_view(), name="api-thing-list"),
    path("api/thing/<int:pk>/", ThingDetail.as_view(), name="api-thing-detail"),
    path("api/docs/", page, name="swagger-ui"),
    path(
        "importer/",
        include(([path("stats/", polled, name="jobs_stats_api")], "importer_dashboard")),
    ),
    path("analytics/", include("analytics.urls")),
    path("admin/", admin.site.urls),
]
