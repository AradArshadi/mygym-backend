from django.urls import path, re_path

from apps.training.transport import endpoint

from . import activity_views as views


def activity_endpoint(read, write=None):
    return endpoint(read, write, write_method='POST' if write else None, feature='T3_ACTIVITY_ENABLED')


urlpatterns = [
    path('workout-executions/', activity_endpoint(views.list_workouts, views.create_workout)),
    path('workout-executions/<str:id>/', activity_endpoint(views.get_workout)),
    path('activities/', activity_endpoint(views.list_activities, views.create_manual_activity)),
    re_path(r'^activities/(?P<id>[0-9]+)/$', activity_endpoint(views.get_activity)),
    path('activities/<str:id>/legacy-notes/', activity_endpoint(views.get_legacy_notes)),
    path('exercises/<str:id>/previous-performance/', activity_endpoint(views.get_previous_performance)),
]
