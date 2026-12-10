from django import forms
from django.contrib import admin, messages

from .models import CallbackReceipt, Merchant, Transaction, TransactionEvent
from .services import PaymentService


class MerchantForm(forms.ModelForm):
    password = forms.CharField(required=False, widget=forms.PasswordInput(render_value=False))
    merchant_pin = forms.CharField(required=False, widget=forms.PasswordInput(render_value=False))

    class Meta:
        model = Merchant
        fields = "__all__"

    def clean(self):
        data = super().clean()
        for name in ("password", "merchant_pin"):
            if not data.get(name):
                if not self.instance.pk:
                    self.add_error(name, "Required")
                else:
                    data[name] = getattr(self.instance, name)
        return data


@admin.register(Merchant)
class MerchantAdmin(admin.ModelAdmin):
    form = MerchantForm
    list_display = ("name", "merchant_code", "scope", "environment", "is_active")
    list_filter = ("environment", "is_active")
    search_fields = ("name", "merchant_code", "scope")


class EventInline(admin.TabularInline):
    model = TransactionEvent
    extra = 0
    can_delete = False
    readonly_fields = ("from_status", "to_status", "source", "payload", "at")

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Transaction)
class TransactionAdmin(admin.ModelAdmin):
    list_display = ("created_at", "kind", "status", "amount", "currency", "msisdn", "ecocash_reference", "sale_ref", "scope", "needs_review")
    list_filter = ("kind", "status", "currency", "needs_review", "merchant")
    search_fields = ("msisdn", "ecocash_reference", "correlator", "sale_ref", "reference_code")
    date_hierarchy = "created_at"
    inlines = [EventInline]
    actions = ["recheck"]

    def get_readonly_fields(self, request, obj=None):
        return [f.name for f in self.model._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.action(description="Re-check with EcoCash")
    def recheck(self, request, queryset):
        count = 0
        for txn in queryset.filter(kind=Transaction.CHARGE).select_related("merchant"):
            PaymentService(txn.merchant).refresh(txn)
            count += 1
        self.message_user(request, f"Checked {count} transactions", messages.SUCCESS)


@admin.register(CallbackReceipt)
class CallbackReceiptAdmin(admin.ModelAdmin):
    list_display = ("received_at", "merchant", "transaction", "verified", "remote_addr")
    readonly_fields = [f.name for f in CallbackReceipt._meta.fields]

    def has_add_permission(self, request):
        return False
