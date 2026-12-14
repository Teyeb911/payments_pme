"""Client du service anti-fraude (trackpay/ai/fraud, FastAPI).

Configuration (.env) :
  FRAUD_API_URL   ex. http://127.0.0.1:8100   (vide = contrôle désactivé)
  FRAUD_API_KEY   clé partagée, envoyée dans l'en-tête X-Fraud-Key

FAIL-OPEN : si le service est absent, lent ou en erreur, check() renvoie None
et le virement continue. Un modèle de fraude ne doit jamais bloquer tout le
commerce ; la panne est seulement journalisée.

Étape 5 : chaque alerte (confirm/block) est enregistrée dans FraudAlert avec
le PAYLOAD exact envoyé au modèle. Quand l'admin l'étiquette (fraude /
légitime), on peut ré-entraîner sur des données réelles, en recalculant les
features avec le même code qu'en production.
"""
import logging
from datetime import timedelta
from decimal import Decimal

import requests
from decouple import config
from django.db.models import Min, Q, Sum
from django.utils import timezone

from .models import FraudAlert, Transaction

logger = logging.getLogger(__name__)
HISTORY = 50
TIMEOUT = 3  # secondes : au-delà, on ne fait pas attendre le commerçant


def recipient_stats(recepteur, at):
    """Historique du DESTINATAIRE sur toute la plateforme, strictement avant `at`.

    Même définition que features.add_recipient_features() côté IA
    (testée là-bas contre une version de référence) : ne pas la modifier
    d'un seul côté, sinon le modèle reçoit des chiffres qu'il ne connaît pas.
    """
    wallet = getattr(recepteur, 'wallet', None)
    if wallet is None:
        return {'seen_before': 0, 'age_days': 0.0, 'n_received_24h': 0, 'n_senders_7d': 0}
    recv = Transaction.objects.filter(wallet_recepteur=wallet, type=Transaction.Type.INTERNE,
                                      statut=Transaction.Statut.SUCCESS, created_at__lt=at)
    first = recv.aggregate(m=Min('created_at'))['m']
    if first is None:
        return {'seen_before': 0, 'age_days': 0.0, 'n_received_24h': 0, 'n_senders_7d': 0}
    return {
        'seen_before': 1,
        'age_days': (at - first).total_seconds() / 86400,
        'n_received_24h': recv.filter(created_at__gte=at - timedelta(hours=24)).count(),
        'n_senders_7d': (recv.filter(created_at__gte=at - timedelta(days=7))
                         .values('wallet_expediteur').distinct().count()),
    }


def build_payload(expediteur, recepteur_phone, montant, at=None, balance_before=None,
                  recepteur=None):
    """Le virement + l'historique du commerçant, tel que vu AVANT `at`."""
    at = at or timezone.now()
    wallet = expediteur.wallet
    past = (Transaction.objects
            .filter(wallet_expediteur=wallet, type=Transaction.Type.INTERNE,
                    statut=Transaction.Statut.SUCCESS, created_at__lt=at)
            .select_related('wallet_recepteur__commercant')
            .order_by('-created_at')[:HISTORY])
    history = [{
        'timestamp': t.created_at.isoformat(),
        'amount': float(t.montant),
        'recipient_phone': t.wallet_recepteur.commercant.telephone or '',
    } for t in reversed(list(past))]
    if balance_before is None:
        balance_before = wallet.balance
    return {
        'sender_id': expediteur.id,
        'amount': float(montant),
        'recipient_phone': recepteur_phone or '',
        'timestamp': at.isoformat(),
        'sender_balance_before': max(float(balance_before), 0.0),
        'sender_account_age_days': max((at - expediteur.created_at).days, 0),
        'sender_kyc_verified': expediteur.kyc_status == 'verified',
        'history': history,
        'recipient_stats': recipient_stats(recepteur, at) if recepteur else None,
    }


def check(expediteur, recepteur, montant):
    """Renvoie le verdict du modèle (+ '_payload'), ou None (fail-open)."""
    url = config('FRAUD_API_URL', default='').rstrip('/')
    if not url or getattr(expediteur, 'wallet', None) is None:
        return None
    payload = build_payload(expediteur, recepteur.telephone, montant, recepteur=recepteur)
    try:
        r = requests.post(f'{url}/score', json=payload, timeout=TIMEOUT,
                          headers={'X-Fraud-Key': config('FRAUD_API_KEY', default='')})
        r.raise_for_status()
        verdict = r.json()
    except Exception as exc:  # noqa: BLE001
        logger.warning('Service anti-fraude indisponible (fail-open) : %s', exc)
        return None

    logger.info('Fraude user=%s montant=%s → %s (score=%s) %s',
                expediteur.id, montant, verdict.get('decision'),
                verdict.get('score'), verdict.get('reasons'))
    verdict['_payload'] = payload
    return verdict


def record(expediteur, recepteur, montant, verdict, outcome, transaction=None):
    """Journalise une alerte. Ne doit jamais casser un virement."""
    try:
        return FraudAlert.objects.create(
            expediteur=expediteur, recepteur=recepteur, montant=montant,
            score=verdict.get('score', 0), decision=verdict.get('decision', ''),
            reasons=verdict.get('reasons', []), payload=verdict.get('_payload', {}),
            model_version=verdict.get('model_version', ''),
            outcome=outcome, transaction=transaction,
        )
    except Exception as exc:  # noqa: BLE001
        logger.error('FraudAlert non enregistrée : %s', exc)
        return None


def report_missed(tx: Transaction, admin_user):
    """Fraude NON détectée (le modèle avait dit « allow ») signalée après coup.

    Ce sont les exemples les plus précieux : les erreurs du modèle. On
    reconstruit le payload tel qu'il était au moment du virement. Le solde
    d'alors est estimé : solde actuel + sorties depuis − entrées depuis.
    """
    if hasattr(tx, 'fraud_alert'):
        alert = tx.fraud_alert
    else:
        w = tx.wallet_expediteur
        since = Q(statut=Transaction.Statut.SUCCESS, created_at__gte=tx.created_at)
        out = (Transaction.objects.filter(since, wallet_expediteur=w)
               .aggregate(s=Sum('montant'))['s'] or Decimal(0))
        inn = (Transaction.objects.filter(since, wallet_recepteur=w)
               .exclude(pk=tx.pk).aggregate(s=Sum('montant'))['s'] or Decimal(0))
        recepteur = tx.wallet_recepteur.commercant
        alert = FraudAlert.objects.create(
            expediteur=tx.commercant, recepteur=recepteur, montant=tx.montant,
            score=0, decision='allow', reasons=[],
            payload=build_payload(tx.commercant, recepteur.telephone, tx.montant,
                                  at=tx.created_at, balance_before=w.balance + out - inn,
                                  recepteur=recepteur),
            outcome=FraudAlert.Outcome.REPORTED, transaction=tx,
        )
    alert.set_label(FraudAlert.Label.FRAUD, admin_user)
    return alert
