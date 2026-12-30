"""User interface routes of netbox-timing, mounted by NetBox under /plugins/timing/."""

from django.urls import URLPattern, URLResolver, include, path
from utilities.urls import get_model_urls

from . import views  # noqa: F401  (registers the pages)

urlpatterns: list[URLPattern | URLResolver] = [
    path("domains/", include(get_model_urls("netbox_timing", "timingdomain", detail=False))),
    path("domains/<int:pk>/", include(get_model_urls("netbox_timing", "timingdomain"))),
    path("clocks/", include(get_model_urls("netbox_timing", "clocknode", detail=False))),
    path("clocks/<int:pk>/", include(get_model_urls("netbox_timing", "clocknode"))),
    path("ports/", include(get_model_urls("netbox_timing", "timingport", detail=False))),
    path("ports/<int:pk>/", include(get_model_urls("netbox_timing", "timingport"))),
    path("sources/", include(get_model_urls("netbox_timing", "timingsource", detail=False))),
    path("sources/<int:pk>/", include(get_model_urls("netbox_timing", "timingsource"))),
]
