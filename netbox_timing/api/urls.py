"""REST API routes of netbox-timing, mounted by NetBox under /api/plugins/timing/."""

from netbox.api.routers import NetBoxRouter

app_name = "netbox_timing"

router = NetBoxRouter()

urlpatterns = router.urls
