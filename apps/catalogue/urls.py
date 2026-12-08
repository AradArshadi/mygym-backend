from django.urls import path

from . import views
from .models import Equipment, Exercise, MuscleGroup, Sport

urlpatterns = [
    path('catalog/revision/', views.catalog_revision, name='v2_catalog_revision'),
    path('sports/', views.catalog_list, {'model': Sport}, name='v2_sports'),
    path('muscle-groups/', views.catalog_list, {'model': MuscleGroup}, name='v2_muscle_groups'),
    path('equipment/', views.catalog_list, {'model': Equipment}, name='v2_equipment'),
    path('exercises/', views.catalog_list, {'model': Exercise}, name='v2_exercises'),
    path('exercises/<str:id>/', views.exercise_detail, name='v2_exercise_detail'),
]
