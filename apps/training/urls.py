from django.urls import path

from . import views
from .transport import endpoint

urlpatterns = [
    path('account/preferences/', endpoint(views.get_preferences, views.patch_preferences, write_method='PATCH',
                                          write_feature='T4_PREFERENCES_ENABLED'), name='v2_preferences'),
    path('training-plans/', endpoint(views.list_plans, views.create_plan, write_method='POST'), name='v2_plans'),
    path('training-plans/<str:id>/', endpoint(views.get_plan, views.archive_plan, write_method='PATCH'), name='v2_plan'),
    path('training-plans/<str:id>/versions/', endpoint(views.list_versions, views.create_version, write_method='POST'), name='v2_versions'),
    path('plan-versions/<str:id>/', endpoint(views.get_version, views.put_draft, write_method='PUT'), name='v2_version'),
    path('plan-versions/<str:id>/publish/', endpoint(write=views.publish_version, write_method='POST'), name='v2_publish'),
    path('plan-versions/<str:id>/abandon/', endpoint(write=views.abandon_version, write_method='POST'), name='v2_abandon'),
]
