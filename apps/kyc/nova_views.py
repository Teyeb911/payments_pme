"""Endpoints TrackPay → NovaKYC (la clé API reste côté serveur).

  GET  nova/status/              {available}
  POST nova/document/            multipart document         → validité de la carte
  POST nova/liveness/session/    {}                         → session_id, token, challenge
  POST nova/liveness/stream/     {session_id, token, frame} → progression des défis
  POST nova/liveness/finalize/   {session_id, token, image?} → verdict de vivacité
  POST nova/verify/              multipart document, selfie → décision allow / deny
"""
import logging

from rest_framework import status
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from . import nova

logger = logging.getLogger(__name__)

_MAX_BYTES = 8 * 1024 * 1024  # 8 Mo par image


def _unavailable(exc):
    logger.warning('NovaKYC indisponible : %s', exc)
    return Response(
        {'success': False, 'code': 'NOVA_UNAVAILABLE',
         'message': 'Service de vérification indisponible.'},
        status=status.HTTP_503_SERVICE_UNAVAILABLE,
    )


def _error(exc):
    logger.error('NovaKYC erreur : %s', exc)
    return Response(
        {'success': False, 'code': 'NOVA_ERROR', 'message': str(exc.detail)},
        status=status.HTTP_502_BAD_GATEWAY,
    )


def _check_files(*files):
    for f in files:
        if f is not None and f.size > _MAX_BYTES:
            return Response(
                {'success': False, 'code': 'IMAGE_TOO_LARGE',
                 'message': 'Image trop lourde (8 Mo max).'},
                status=status.HTTP_400_BAD_REQUEST,
            )
    return None


class _NovaView(APIView):
    permission_classes = [IsAuthenticated]

    def call(self, fn, *args, **kwargs):
        try:
            return Response({'success': True, 'data': fn(*args, **kwargs)})
        except nova.NovaUnavailable as exc:
            return _unavailable(exc)
        except nova.NovaError as exc:
            return _error(exc)


class NovaStatusView(APIView):
    """GET — l'app choisit le parcours NovaKYC seulement s'il est disponible."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response({'success': True, 'available': nova.is_available()})


class NovaDocumentView(_NovaView):
    parser_classes = [MultiPartParser]

    def post(self, request):
        document = request.FILES.get('document')
        if not document:
            return Response({'success': False, 'code': 'MISSING_IMAGES',
                             'message': 'Photo de la carte requise.'},
                            status=status.HTTP_400_BAD_REQUEST)
        return _check_files(document) or self.call(nova.verify_document, document)


class NovaLivenessSessionView(_NovaView):
    parser_classes = [JSONParser]

    def post(self, request):
        return self.call(nova.liveness_session)


class NovaLivenessStreamView(_NovaView):
    parser_classes = [JSONParser]

    def post(self, request):
        d = request.data
        if not (d.get('session_id') and d.get('token') and d.get('frame')):
            return Response({'success': False, 'code': 'BAD_REQUEST'},
                            status=status.HTTP_400_BAD_REQUEST)
        return self.call(nova.liveness_stream, d['session_id'], d['token'], d['frame'])


class NovaLivenessFinalizeView(_NovaView):
    parser_classes = [JSONParser]

    def post(self, request):
        d = request.data
        if not (d.get('session_id') and d.get('token')):
            return Response({'success': False, 'code': 'BAD_REQUEST'},
                            status=status.HTTP_400_BAD_REQUEST)
        return self.call(nova.liveness_finalize, d['session_id'], d['token'], d.get('image'))


class NovaVerifyView(_NovaView):
    parser_classes = [MultiPartParser]

    def post(self, request):
        document = request.FILES.get('document')
        selfie = request.FILES.get('selfie')
        if not document or not selfie:
            return Response({'success': False, 'code': 'MISSING_IMAGES',
                             'message': 'Photo de la carte et selfie requis.'},
                            status=status.HTTP_400_BAD_REQUEST)
        bad = _check_files(document, selfie)
        if bad:
            return bad
        try:
            r = nova.verify_identity(document, selfie)
        except nova.NovaUnavailable as exc:
            return _unavailable(exc)
        except nova.NovaError as exc:
            return _error(exc)

        scores = r.get('scores') or {}
        explain = r.get('explainability') or {}
        data = {
            'kyc_passed': r.get('decision') == 'allow',
            'decision': r.get('decision'),
            'status': r.get('status'),
            'similarity': scores.get('similarity_score'),
            'liveness_score': scores.get('liveness_score'),
            'risk_score': scores.get('risk_score'),
            'risk_flags': explain.get('risk_flags') or [],
            'factors': [
                f.get('factor') for f in explain.get('decision_factors') or []
                if f.get('impact') == 'negative'
            ],
            'request_id': (r.get('audit') or {}).get('request_id'),
        }
        logger.info('NovaKYC verify user=%s decision=%s similarity=%s',
                    request.user.id, data['decision'], data['similarity'])
        return Response({'success': True, 'data': data})
