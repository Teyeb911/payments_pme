from django.contrib import admin, messages

from . import fraud
from .models import FraudAlert, Transaction


@admin.register(Transaction)
class TransactionAdmin(admin.ModelAdmin):
    list_display   = [
        'reference', 'commercant', 'type', 'montant',
        'frais', 'statut', 'created_at'
    ]
    list_filter    = ['type', 'statut', 'created_at']
    search_fields  = ['reference', 'commercant__telephone', 'description']
    readonly_fields = [
        'reference', 'frais', 'montant_total',
        'created_at', 'updated_at'
    ]
    ordering       = ['-created_at']
    actions        = ['signaler_fraude']

    def montant_total(self, obj):
        return obj.montant_total
    montant_total.short_description = 'Total (montant + frais)'

    @admin.action(description='🚩 Signaler comme fraude (non détectée par l\'IA)')
    def signaler_fraude(self, request, queryset):
        n = 0
        for tx in queryset.filter(type=Transaction.Type.INTERNE):
            fraud.report_missed(tx, request.user)
            n += 1
        self.message_user(request, f'{n} virement(s) signalé(s) comme fraude.', messages.WARNING)


@admin.register(FraudAlert)
class FraudAlertAdmin(admin.ModelAdmin):
    list_display  = ['created_at', 'expediteur', 'montant', 'score', 'decision',
                     'outcome', 'label', 'model_version']
    list_filter   = ['label', 'decision', 'outcome', 'model_version']
    search_fields = ['expediteur__telephone', 'recepteur__telephone']
    readonly_fields = [f.name for f in FraudAlert._meta.fields if f.name != 'label']
    actions       = ['marquer_fraude', 'marquer_legitime']

    def _label(self, request, queryset, label):
        for a in queryset:
            a.set_label(label, request.user)
        self.message_user(request, f'{queryset.count()} alerte(s) étiquetée(s).')

    @admin.action(description='✅ Fraude confirmée')
    def marquer_fraude(self, request, queryset):
        self._label(request, queryset, FraudAlert.Label.FRAUD)

    @admin.action(description='👍 Fausse alerte (légitime)')
    def marquer_legitime(self, request, queryset):
        self._label(request, queryset, FraudAlert.Label.LEGIT)
