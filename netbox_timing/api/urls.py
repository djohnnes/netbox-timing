"""REST API routes of netbox-timing, mounted by NetBox under /api/plugins/timing/."""

from netbox.api.routers import NetBoxRouter

from . import views

app_name = "netbox_timing"

router = NetBoxRouter()
router.register("domains", views.TimingDomainViewSet)
router.register("clocks", views.ClockNodeViewSet)
router.register("ports", views.TimingPortViewSet)
router.register("sources", views.TimingSourceViewSet)

urlpatterns = router.urls
