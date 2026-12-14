"""Client NovaKYC (microservice de vérification d'identité).

Configuration (.env) :
  NOVA_KYC_URL     URL du service (défaut : http://13.61.190.119:8000)
  NOVA_KYC_KEY     clé API envoyée dans l'en-tête Secure-Nova-Key
  NOVA_KYC_TENANT  identifiant du tenant (défaut : trackpay)

Parcours recommandé par l'équipe NovaKYC :
  1. /api/kyc/document/verify    carte en base64 (préfixe data:image/...;base64, requis)
  2. /api/kyc/liveness/session   → /liveness/stream (images caméra) → /liveness/finalize
  3. /api/kyc/verify             carte + selfie final (multipart) → allow / deny
"""
import base64
import logging

import requests
from decouple import config

logger = logging.getLogger(__name__)

LIVENESS_CHALLENGES = ['blink', 'look_left', 'look_right']


class NovaUnavailable(Exception):
    """Clé absente ou service injoignable."""


class NovaError(Exception):
    def __init__(self, status_code, detail):
        super().__init__(f'NovaKYC {status_code}: {detail}')
        self.status_code = status_code
        self.detail = detail


def _url():
    return config('NOVA_KYC_URL', default='http://13.61.190.119:8000').rstrip('/')


def _key():
    return config('NOVA_KYC_KEY', default='')


def tenant():
    return config('NOVA_KYC_TENANT', default='trackpay')


def is_available():
    return bool(_key())


def _request(path, *, json=None, files=None, timeout=60):
    if not is_available():
        raise NovaUnavailable('NOVA_KYC_KEY non configurée')
    try:
        resp = requests.post(
            f'{_url()}{path}', json=json, files=files,
            headers={'Secure-Nova-Key': _key()}, timeout=timeout,
        )
    except requests.RequestException as exc:
        raise NovaUnavailable(str(exc)) from exc
    if resp.status_code in (401, 403):
        logger.error('NovaKYC refuse la clé API (%s)', resp.status_code)
        raise NovaUnavailable('Clé NovaKYC refusée')
    if resp.status_code == 503:
        raise NovaUnavailable('NovaKYC 503')
    if resp.status_code >= 400:
        try:
            detail = resp.json().get('detail', resp.text)
        except ValueError:
            detail = resp.text
        raise NovaError(resp.status_code, detail)
    return resp.json()


def _post(path, payload, timeout=60):
    return _request(path, json=payload, timeout=timeout)


def b64(django_file):
    django_file.seek(0)
    return base64.b64encode(django_file.read()).decode()


def data_uri(django_file):
    mime = getattr(django_file, 'content_type', '') or 'image/jpeg'
    if not mime.startswith('image/'):
        mime = 'image/jpeg'
    return f'data:{mime};base64,{b64(django_file)}'


# ── 1. Document ────────────────────────────────────────────────────────
def verify_document(document_file):
    return _post('/api/kyc/document/verify', {
        'document_image': data_uri(document_file),
        'tenant_id': tenant(),
    }, timeout=120)


# ── 2. Vivacité (liveness active) ─────────────────────────────────────
def liveness_session(challenges=None, timeout_seconds=120):
    return _post('/api/kyc/liveness/session', {
        'tenant_id': tenant(),
        'challenges': challenges or LIVENESS_CHALLENGES,
        'timeout_seconds': timeout_seconds,
    })


def liveness_stream(session_id, token, frame_b64):
    return _post('/api/kyc/liveness/stream', {
        'session_id': session_id, 'token': token, 'frame_base64': frame_b64,
    }, timeout=30)


def liveness_finalize(session_id, token, image_b64=None):
    payload = {'session_id': session_id, 'token': token}
    if image_b64:
        payload['image_base64'] = image_b64
    return _post('/api/kyc/liveness/finalize', payload, timeout=90)


# ── 3. Décision : carte vs selfie ─────────────────────────────────────
def verify_identity(document_file, selfie_file):
    document_file.seek(0)
    selfie_file.seek(0)
    return _request('/api/kyc/verify', files={
        'image1': ('document.jpg', document_file.read(), 'image/jpeg'),
        'image2': ('selfie.jpg', selfie_file.read(), 'image/jpeg'),
    }, timeout=150)
