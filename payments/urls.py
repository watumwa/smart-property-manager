from django.urls import path
from . import views, custody, offline

urlpatterns = [
    path('cash/sync/', offline.sync_cash, name='cash-sync'),
    path('<int:pk>/receipt/sms/', views.queue_receipt_sms, name='receipt-sms'),
    path('cash/workspace/', custody.workspace, name='collector-workspace'),
    path('cash/handover/<int:pk>/deposit/', custody.deposit, name='cash-deposit'),
    path('cash/deposit/<int:pk>/reconcile/', custody.reconcile_deposit, name='cash-deposit-reconcile'),
    path('cash/handover/<int:pk>/resolve/', custody.resolve, name='cash-handover-resolve'),
    path('cash/custody/', custody.centre, name='cash-custody'),
    path('cash/handover/', custody.submit, name='cash-handover-submit'),
    path('cash/handover/<int:pk>/receive/', custody.receive, name='cash-handover-receive'),
    path("", views.payment_list, name="payment-list"),
    path("cash/record/", views.record_cash, name="record-cash-payment"),
    path("import/", views.import_statement, name="import-statement"),
    path(
        "transactions/<int:pk>/match/",
        views.match_bank_transaction,
        name="match-bank-transaction",
    ),
    path("<int:pk>/verify/", views.verify_payment, name="verify-payment"),
    path("<int:pk>/receipt/", views.payment_receipt, name="payment-receipt"),
]
