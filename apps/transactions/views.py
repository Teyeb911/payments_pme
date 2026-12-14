from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404
from rest_framework import generics, status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions import IsAdmin, IsCommerçant
from core.utils import success_response
from apps.wallets.models import Wallet
from .filters import TransactionFilter
from .models import Transaction
from .serializers import (
    DashboardSerializer,
    TransactionSerializer,
    TransfertInterneSerializer,
)
from .services import TransfertService
from . import fraud


class HistoriqueView(generics.ListAPIView):
    serializer_class   = TransactionSerializer
    permission_classes = [IsAuthenticated, IsCommerçant]
    filterset_class    = TransactionFilter
    search_fields      = ['reference', 'description']
    ordering_fields    = ['created_at', 'montant']
    ordering           = ['-created_at']

    def get_queryset(self):
        wallet = Wallet.objects.filter(commercant=self.request.user).first()
        if not wallet:
            return Transaction.objects.none()
        return Transaction.objects.filter(
            Q(wallet_expediteur=wallet) | Q(wallet_recepteur=wallet)
        ).select_related(
            'commercant',
            'wallet_expediteur__commercant',
            'wallet_recepteur__commercant',
        )


class TransactionDetailView(generics.RetrieveAPIView):
    serializer_class   = TransactionSerializer
    permission_classes = [IsAuthenticated, IsCommerçant]

    def get_queryset(self):
        wallet = Wallet.objects.filter(commercant=self.request.user).first()
        if not wallet:
            return Transaction.objects.none()
        return Transaction.objects.filter(
            Q(wallet_expediteur=wallet) | Q(wallet_recepteur=wallet)
        )


class TransfertInterneView(APIView):
    permission_classes = [IsAuthenticated, IsCommerçant]

    def post(self, request):
        serializer = TransfertInterneSerializer(
            data=request.data, context={'request': request}
        )
        serializer.is_valid(raise_exception=True)

        # 🛡️ Contrôle anti-fraude AVANT tout mouvement d'argent (fail-open).
        recepteur = serializer.get_recepteur()
        montant = serializer.validated_data['montant']
        verdict = fraud.check(request.user, recepteur, montant)
        confirmed = str(request.data.get('fraud_confirmed', '')).lower() in ('true', '1')
        if verdict and verdict.get('decision') == 'block':
            fraud.record(request.user, recepteur, montant, verdict, 'blocked')
            return Response(
                {'success': False, 'code': 'FRAUD_BLOCKED',
                 'message': 'Virement bloqué par sécurité. Contactez le support si c\'est une erreur.',
                 'reasons': verdict.get('reasons', [])},
                status=status.HTTP_403_FORBIDDEN,
            )
        if verdict and verdict.get('decision') == 'confirm' and not confirmed:
            fraud.record(request.user, recepteur, montant, verdict, 'pending')
            return Response(
                {'success': False, 'code': 'FRAUD_CONFIRM',
                 'message': 'Ce virement est inhabituel. Confirmez-vous l\'opération ?',
                 'reasons': verdict.get('reasons', [])},
                status=status.HTTP_409_CONFLICT,
            )

        try:
            transaction = TransfertService.executer(
                expediteur  = request.user,
                recepteur   = recepteur,
                montant     = montant,
                description = serializer.validated_data.get('description', ''),
            )
        except (ValueError, ValidationError) as e:
            return Response(
                {'success': False, 'message': str(e)},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except Exception as e:
            return Response(
                {'success': False, 'message': f'Erreur inattendue: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        if verdict and verdict.get('decision') == 'confirm':
            # Le commerçant a confirmé : à vérifier par l'admin (vraie fraude ?)
            fraud.record(request.user, recepteur, montant, verdict, 'confirmed', transaction)

        return Response(
            success_response(
                data=TransactionSerializer(transaction).data,
                message='Transfert effectué avec succès. Frais : 0 MRU',
            ),
            status=status.HTTP_201_CREATED,
        )


class AnnulerTransactionView(APIView):
    permission_classes = [IsAuthenticated, IsCommerçant]

    def post(self, request, pk):
        transaction = get_object_or_404(Transaction, id=pk)
        try:
            transaction = TransfertService.annuler(transaction, request.user)
        except (ValueError, PermissionError, ValidationError) as e:
            return Response(
                {'success': False, 'message': str(e)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(success_response(
            data=TransactionSerializer(transaction).data,
            message='Transaction annulée.',
        ))


class DashboardView(APIView):
    permission_classes = [IsAuthenticated, IsCommerçant]

    def get(self, request):
        wallet = Wallet.objects.filter(commercant=request.user).first()
        if not wallet:
            return Response(success_response(data=DashboardSerializer({
                'wallet_balance': 0,
                'total_envoye': 0,
                'total_recu': 0,
                'nb_transactions': 0,
                'dernieres_transactions': [],
            }).data))

        qs_emises = Transaction.objects.filter(
            wallet_expediteur=wallet,
            statut=Transaction.Statut.SUCCESS,
        )
        qs_recues = Transaction.objects.filter(
            wallet_recepteur=wallet,
            statut=Transaction.Statut.SUCCESS,
        )
        dernieres = Transaction.objects.filter(
            Q(wallet_expediteur=wallet) | Q(wallet_recepteur=wallet)
        ).order_by('-created_at')[:10]

        data = {
            'wallet_balance':         wallet.balance,
            'total_envoye':           qs_emises.aggregate(t=Sum('montant'))['t'] or 0,
            'total_recu':             qs_recues.aggregate(t=Sum('montant'))['t'] or 0,
            'nb_transactions':        qs_emises.count() + qs_recues.count(),
            'dernieres_transactions':dernieres,
        }

        return Response(success_response(data=DashboardSerializer(data).data))


class AllTransactionsView(generics.ListAPIView):
    queryset = Transaction.objects.select_related(
        'commercant',
        'wallet_expediteur__commercant',
        'wallet_recepteur__commercant',
    ).order_by('-created_at')
    serializer_class   = TransactionSerializer
    permission_classes = [IsAuthenticated, IsAdmin]
    filterset_class    = TransactionFilter
    search_fields      = ['reference', 'commercant__telephone']
    ordering_fields    = ['created_at', 'montant', 'statut']
