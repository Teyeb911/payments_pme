"""Exporte les alertes ÉTIQUETÉES pour le ré-entraînement (format JSONL).

  python manage.py export_fraud_feedback --out ../ai/fraud/data/feedback.jsonl
"""
import json

from django.core.management.base import BaseCommand

from apps.transactions.models import FraudAlert


class Command(BaseCommand):
    help = 'Exporte les alertes fraude étiquetées (fraude / légitime) en JSONL.'

    def add_arguments(self, parser):
        parser.add_argument('--out', default='feedback.jsonl')

    def handle(self, *args, out, **kw):
        qs = FraudAlert.objects.exclude(label='').order_by('created_at')
        with open(out, 'w', encoding='utf-8') as f:
            for a in qs:
                f.write(json.dumps({
                    'alert_id': a.id, 'label': a.label, 'outcome': a.outcome,
                    'decision': a.decision, 'score': a.score,
                    'model_version': a.model_version, 'payload': a.payload,
                }, ensure_ascii=False) + '\n')
        n_fraud = qs.filter(label='fraud').count()
        self.stdout.write(self.style.SUCCESS(
            f'{qs.count()} alertes exportées ({n_fraud} fraudes, '
            f'{qs.count() - n_fraud} légitimes) → {out}'))
