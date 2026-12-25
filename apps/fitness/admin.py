from django.conf import settings
from django.contrib import admin

from .models import WorkoutGoal, WorkoutLog


@admin.register(WorkoutGoal)
class WorkoutGoalAdmin(admin.ModelAdmin):
    list_display = ('user', 'weekly_target', 'updated_at')
    search_fields = ('user__username', 'user__email')


@admin.register(WorkoutLog)
class WorkoutLogAdmin(admin.ModelAdmin):
    list_display = ('user', 'title', 'workout_type', 'duration_minutes', 'logged_at', 'source')
    list_filter = ('source', 'workout_type', 'logged_at')
    search_fields = ('user__username', 'user__email', 'title', 'workout_type')

    def has_add_permission(self, request):
        return not settings.T3_LEGACY_DUAL_WRITE_ENABLED and super().has_add_permission(request)

    def has_change_permission(self, request, obj=None):
        return (not settings.T3_LEGACY_DUAL_WRITE_ENABLED and not getattr(obj, 'activity_link', None)
                and super().has_change_permission(request, obj))

    def has_delete_permission(self, request, obj=None):
        return (not settings.T3_LEGACY_DUAL_WRITE_ENABLED and not getattr(obj, 'activity_link', None)
                and super().has_delete_permission(request, obj))

    def get_actions(self, request):
        actions = super().get_actions(request)
        if self.model.objects.filter(activity_link__isnull=False).exists():
            actions.pop('delete_selected', None)
        return actions
