from django.urls import path
from . import views

urlpatterns = [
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
