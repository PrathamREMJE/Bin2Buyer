
from django.contrib import admin
from .models import User


@admin.register(User)
class UserAdmin(admin.ModelAdmin):

    list_display = (
        'user_id',
        'name',
        'email',
        'phone',
        'role',
        'status',
        'is_staff',
    )

    list_filter = (
        'role',
        'status',
        'is_staff',
    )

    search_fields = (
        'name',
        'email',
        'phone',
    )

    ordering = ('user_id',)

    readonly_fields = (
        'password',
        'last_login',
        'created_at',
    )

    fieldsets = (
        ('Account Information', {
            'fields': (
                'name',
                'email',
                'password',
                'phone',
                'address',
            )
        }),

        ('Role and Organization', {
            'fields': (
                'role',
                'organization',
                'status',
            )
        }),

        ('Permissions', {
            'fields': (
                'is_staff',
                'is_superuser',
                'groups',
                'user_permissions',
            )
        }),

        ('Important Dates', {
            'fields': (
                'last_login',
                'created_at',
            )
        }),
    )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
