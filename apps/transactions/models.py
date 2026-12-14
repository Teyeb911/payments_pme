from django.conf import settings
from django.db import models
from core.models import TimeStampedModel
from core.utils import generate_reference


class Transaction(TimeStampedModel):

    class Type(models.TextChoices):
        INTERNE     = 'interne',     'Transfert Interne'
        EXTERNE     = 'externe',     'Paiement Externe'
        CHARGEMENT       = 'chargement',       'Chargement Wallet'
        INTEROP_RECEIVED = 'interop_received', 'Reception interop'

    class Statut(models.TextChoices):
        PENDING   = 'pending',   'En attente'
        SUCCESS   = 'success',   'Succès'
        FAILED    = 'failed',    'Échoué'
        CANCELLED = 'cancelled', 'Annulé'

    # ── Relations ────────────────────────────────────
    commercant = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='transactions',
        limit_choices_to={'role': 'commercant'},
    )
    wallet_expediteur = models.ForeignKey(
        'wallets.Wallet',
        on_delete=models.CASCADE,
        related_name='transactions_emises',
    )
    wallet_recepteur = models.ForeignKey(
        'wallets.Wallet',
        on_delete=models.CASCADE,
        related_name='transactions_recues',
    )
    compte_externe = models.ForeignKey(
        'comptes.CompteExterne',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='transactions',
    )

    # ── Montants ─────────────────────────────────────
    montant = models.DecimalField(max_digits=15, decimal_places=2)
    frais   = models.DecimalField(max_digits=8,  decimal_places=2, default=0)

    # ── Metadata ─────────────────────────────────────
    type        = models.CharField(max_length=20, choices=Type.choices, db_index=True)
    statut      = models.CharField(max_length=20, choices=Statut.choices, default=Statut.PENDING, db_index=True)
    reference   = models.CharField(max_length=64, unique=True, db_index=True)
    description = models.TextField(blank=True)

    class Meta:
        db_table     = 'transactions'
        verbose_name = 'Transaction'
        ordering     = ['-created_at']

    def __str__(self) -> str:
        return f'[{self.type}] {self.reference} — {self.montant} ({self.statut})'

    # ── Save hook ────────────────────────────────────
    def save(self, *args, **kwargs):
        if not self.reference:
            self.reference = generate_reference()
        # Transactions internes toujours gratuites
        if self.type == self.Type.INTERNE:
            self.frais = 0
        super().save(*args, **kwargs)

    # ── Properties ───────────────────────────────────
    @property
    def montant_total(self):
        return self.montant + self.frais

    @property
    def is_annulable(self) -> bool:
        return self.statut == self.Statut.PENDING


class FraudAlert(models.Model):
    """Étape 5 — chaque décision « suspecte » du modèle + l'étiquette humaine.

    payload = exactement ce qui a été envoyé au service de scoring : on pourra
    recalculer les features avec le même code et ré-entraîner le modèle.
    """

    class Outcome(models.TextChoices):
        BLOCKED   = 'blocked',   'Bloqué'
        PENDING   = 'pending',   'Confirmation demandée'
        CONFIRMED = 'confirmed', 'Confirmé par le commerçant'
        REPORTED  = 'reported',  'Fraude non détectée signalée'

    class Label(models.TextChoices):
        UNKNOWN = '',      'À vérifier'
        FRAUD   = 'fraud', 'Fraude'
        LEGIT   = 'legit', 'Légitime'

    expediteur = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                                   related_name='fraud_alerts')
    recepteur = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                  null=True, related_name='+')
    transaction = models.OneToOneField(Transaction, on_delete=models.SET_NULL, null=True,
                                       blank=True, related_name='fraud_alert')
    montant = models.DecimalField(max_digits=15, decimal_places=2)
    score = models.FloatField()
    decision = models.CharField(max_length=10, db_index=True)
    reasons = models.JSONField(default=list, blank=True)
    payload = models.JSONField(default=dict)
    model_version = models.CharField(max_length=40, blank=True)
    outcome = models.CharField(max_length=10, choices=Outcome.choices, db_index=True)
    label = models.CharField(max_length=5, choices=Label.choices, default='', blank=True,
                             db_index=True)
    labeled_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                   null=True, blank=True, related_name='+')
    labeled_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = 'fraud_alerts'
        ordering = ['-created_at']
        verbose_name = 'Alerte fraude'

    def __str__(self) -> str:
        return f'{self.decision} {self.montant} MRU ({self.score:.2f}) — {self.get_label_display()}'

    def set_label(self, label, user):
        from django.utils import timezone
        self.label, self.labeled_by, self.labeled_at = label, user, timezone.now()
        self.save(update_fields=['label', 'labeled_by', 'labeled_at'])
