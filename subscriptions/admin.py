from django.contrib import admin

from common.admin import ReadOnlyAdmin

from .models import CreditTransaction, Payment, Plan, Subscription

admin.site.register(Plan, ReadOnlyAdmin)
admin.site.register(Subscription, ReadOnlyAdmin)
admin.site.register(Payment, ReadOnlyAdmin)
admin.site.register(CreditTransaction, ReadOnlyAdmin)
