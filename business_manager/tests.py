from io import BytesIO
from unittest.mock import patch

import datetime
from decimal import Decimal
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from django.test import TestCase
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from .models import (
    Customer,
    Invoice,
    InvoiceNumberSequence,
    Quote,
    ReleasedInvoiceNumber,
    Transaction,
    invoice_number_value,
)
from .receipt_ocr import extract_receipt_image, parse_receipt_text


class AdminDashboardTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_superuser(
            username="admin",
            email="admin@example.com",
            password="test-password",
        )
        self.client.force_login(self.user)

    def test_dashboard_shows_metrics_and_model_app_list(self):
        customer = Customer.objects.create(
            name="Dashboard Test",
            email="dashboard-test@example.com",
        )
        quote = Quote.objects.create(
            customer=customer,
            service_type="Lawn Maintenance",
            estimated_total="42.50",
            status="pending",
        )
        Invoice.objects.create(
            customer=customer,
            due_date="2026-12-01",
            final_amount="42.50",
            status="unpaid",
        )

        response = self.client.get(reverse("admin:index"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Pending Quote Requests")
        self.assertContains(response, "Outstanding Invoices")
        self.assertContains(response, "Unpaid Revenue Pipeline")
        metrics = {item["title"]: item["metric"] for item in response.context["kpi_metrics"]}
        self.assertEqual(metrics["Pending Quote Requests"], 1)
        self.assertEqual(metrics["Outstanding Invoices"], 1)
        self.assertEqual(metrics["Unpaid Revenue Pipeline"], "$42.50")
        self.assertContains(response, "$42.50")
        self.assertContains(response, reverse("admin:business_manager_customer_changelist"))
        self.assertContains(response, reverse("admin:business_manager_quote_changelist"))
        self.assertContains(response, reverse("admin:business_manager_invoice_changelist"))

        quote.status = "converted"
        quote.save(update_fields=["status"])
        invoice = Invoice.objects.get(customer=customer)
        invoice.status = "paid"
        invoice.save(update_fields=["status"])
        invoice.refresh_from_db()
        self.assertEqual(invoice.paid_date, timezone.localdate())
        invoice_income = Transaction.objects.get(source_invoice=invoice)
        self.assertEqual(invoice_income.amount, invoice.final_amount)
        self.assertEqual(invoice_income.transaction_type, "income")
        invoice.save()
        self.assertEqual(Transaction.objects.filter(source_invoice=invoice).count(), 1)

        invoice.final_amount = "47.50"
        invoice.save(update_fields=["final_amount"])
        invoice_income.refresh_from_db()
        self.assertEqual(invoice_income.amount, Decimal("47.50"))

        response = self.client.get(reverse("admin:index"))
        metrics = {item["title"]: item["metric"] for item in response.context["kpi_metrics"]}
        self.assertEqual(metrics["Pending Quote Requests"], 0)
        self.assertEqual(metrics["Outstanding Invoices"], 0)
        self.assertEqual(metrics["Unpaid Revenue Pipeline"], "$0.00")

        invoice.status = "unpaid"
        invoice.save(update_fields=["status"])
        self.assertFalse(Transaction.objects.filter(source_invoice=invoice).exists())

    def test_transaction_add_page_has_one_read_receipt_button(self):
        response = self.client.get(reverse("admin:business_manager_transaction_add"))

        self.assertContains(response, 'id="read-receipt-button"', count=1)
        self.assertContains(response, 'id="receipt-ocr-status"', count=1)
        self.assertContains(response, "business_manager/admin_extra.css")

    @patch("business_manager.admin.extract_receipt_image")
    def test_receipt_ocr_admin_endpoint_returns_suggestions(self, extract_receipt_image):
        add_response = self.client.get(reverse("admin:business_manager_transaction_add"))
        self.assertEqual(add_response.status_code, 200)
        self.assertContains(add_response, "Read receipt")
        self.assertContains(add_response, "receipt_ocr.js")

        suggestions = {
            "transaction_type": "expense",
            "date": "2026-11-09",
            "merchant": "Garden Supply",
            "category": "Receipt purchase",
            "description": "Potting soil",
            "subtotal": "20.00",
            "tax_amount": "2.60",
            "amount": "22.60",
        }
        extract_receipt_image.return_value = suggestions
        receipt = SimpleUploadedFile("receipt.png", b"receipt image", content_type="image/png")

        response = self.client.post(
            reverse("admin:business_manager_transaction_receipt_ocr"),
            {"receipt": receipt},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["fields"], suggestions)
        extract_receipt_image.assert_called_once()

    def test_dashboard_summarizes_current_month_transactions(self):
        today = timezone.localdate()
        previous_month = today.replace(day=1) - datetime.timedelta(days=1)
        Transaction.objects.create(
            transaction_type="income",
            date=today,
            category="Service payment",
            description="Mowing",
            amount="250.00",
        )
        Transaction.objects.create(
            transaction_type="expense",
            date=today,
            category="Fuel",
            amount="40.00",
        )
        Transaction.objects.create(
            transaction_type="income",
            date=previous_month,
            category="Service payment",
            amount="900.00",
        )

        response = self.client.get(reverse("admin:index"))

        self.assertEqual(response.status_code, 200)
        metrics = {item["title"]: item["metric"] for item in response.context["kpi_metrics"]}
        self.assertEqual(metrics["Income This Month"], "$250.00")
        self.assertEqual(metrics["Expenses This Month"], "$40.00")
        self.assertEqual(metrics["Net This Month"], "$210.00")
        self.assertContains(response, "Recent Income &amp; Expenses")
        self.assertContains(response, "Mowing")
        self.assertContains(response, reverse("admin:business_manager_transaction_add"))
        self.assertContains(response, reverse("admin:business_manager_transaction_changelist"))

    @patch("business_manager.admin.extract_receipt_image")
    def test_receipt_ocr_admin_endpoint_returns_suggestions(self, extract_receipt_image):
        suggestions = {
            "transaction_type": "expense",
            "date": "2026-11-09",
            "merchant": "Garden Supply",
            "category": "Receipt purchase",
            "description": "Potting soil",
            "subtotal": "20.00",
            "tax_amount": "2.60",
            "amount": "22.60",
        }
        extract_receipt_image.return_value = suggestions
        receipt = SimpleUploadedFile("receipt.png", b"receipt image", content_type="image/png")

        response = self.client.post(
            reverse("admin:business_manager_transaction_receipt_ocr"),
            {"receipt": receipt},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["fields"], suggestions)
        extract_receipt_image.assert_called_once()


class InvoicePaymentTransactionAdminTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_superuser(
            username="admin",
            email="admin@example.com",
            password="test-password",
        )
        self.client.force_login(self.user)
        customer = Customer.objects.create(name="Paid Client", email="paid@example.com")
        self.invoice = Invoice.objects.create(
            customer=customer,
            due_date=timezone.localdate(),
            final_amount="250.00",
            status="paid",
        )
        self.payment = self.invoice.income_transaction
        self.manual = Transaction.objects.create(
            transaction_type="expense",
            category="Fuel",
            amount="40.00",
        )

    def test_invoice_payment_fields_are_read_only(self):
        url = reverse("admin:business_manager_transaction_change", args=[self.payment.pk])

        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'name="amount"')
        self.assertNotContains(
            response, reverse("admin:business_manager_transaction_delete", args=[self.payment.pk])
        )

        self.client.post(url, {"amount": "1.00", "transaction_type": "expense"})
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.amount, Decimal("250.00"))
        self.assertEqual(self.payment.transaction_type, "income")

    def test_invoice_payment_has_no_read_receipt_button(self):
        response = self.client.get(
            reverse("admin:business_manager_transaction_change", args=[self.payment.pk])
        )

        self.assertNotContains(response, 'id="read-receipt-button"')
        self.assertContains(response, "Invoice payment amounts come from the invoice.")

    def test_invoice_payment_cannot_be_deleted(self):
        url = reverse("admin:business_manager_transaction_delete", args=[self.payment.pk])

        response = self.client.post(url, {"post": "yes"})

        self.assertEqual(response.status_code, 403)
        self.assertTrue(Transaction.objects.filter(pk=self.payment.pk).exists())

    def test_bulk_delete_blocks_invoice_payments(self):
        response = self.client.post(
            reverse("admin:business_manager_transaction_changelist"),
            {
                "action": "delete_selected",
                "_selected_action": [self.payment.pk, self.manual.pk],
                "post": "yes",
            },
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(Transaction.objects.count(), 2)

    def test_manual_transactions_stay_editable_and_deletable(self):
        change_url = reverse("admin:business_manager_transaction_change", args=[self.manual.pk])
        response = self.client.get(change_url)
        self.assertContains(response, 'name="amount"')

        response = self.client.post(
            reverse("admin:business_manager_transaction_delete", args=[self.manual.pk]),
            {"post": "yes"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Transaction.objects.filter(pk=self.manual.pk).exists())

    def test_deleting_invoice_still_removes_its_payment(self):
        response = self.client.post(
            reverse("admin:business_manager_invoice_delete", args=[self.invoice.pk]),
            {"post": "yes"},
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(Transaction.objects.filter(pk=self.payment.pk).exists())


class InvoiceNumberTests(TestCase):
    """Numbers only go up, and a deleted unsent number may be used one more time."""

    def setUp(self):
        self.customer = Customer.objects.create(name="Number Client", email="numbers@example.com")

    def make(self):
        return Invoice.objects.create(
            customer=self.customer,
            due_date=timezone.localdate(),
            final_amount="10.00",
        )

    def released(self):
        return sorted(ReleasedInvoiceNumber.objects.values_list("number", flat=True))

    def test_first_invoice_starts_at_1001(self):
        self.assertEqual(self.make().invoice_number, "INV-1001")

    def test_numbers_go_up_one_by_one(self):
        numbers = [self.make().invoice_number for _ in range(3)]
        self.assertEqual(numbers, ["INV-1001", "INV-1002", "INV-1003"])

    def test_delete_then_recreate_uses_the_number_once(self):
        first = self.make()
        self.assertEqual(first.invoice_number, "INV-1001")

        first.delete()
        self.assertEqual(self.released(), [1001])

        second = self.make()
        self.assertEqual(second.invoice_number, "INV-1001")
        self.assertEqual(self.released(), [])

        third = self.make()
        self.assertEqual(third.invoice_number, "INV-1002")
        self.assertEqual(self.released(), [])

    def test_two_deletes_give_each_number_out_once(self):
        first = self.make()
        second = self.make()
        first.delete()
        second.delete()
        self.assertEqual(self.released(), [1001, 1002])

        third = self.make()
        fourth = self.make()
        self.assertEqual([third.invoice_number, fourth.invoice_number], ["INV-1001", "INV-1002"])
        self.assertEqual(self.released(), [])

        fifth = self.make()
        self.assertEqual(fifth.invoice_number, "INV-1003")

    def test_live_invoices_never_share_a_number(self):
        self.make()
        second = self.make()
        self.make()
        second.delete()
        reused = self.make()

        self.assertEqual(reused.invoice_number, "INV-1002")
        numbers = list(Invoice.objects.values_list("invoice_number", flat=True))
        self.assertEqual(len(numbers), len(set(numbers)))

    def test_emailed_number_is_never_reused(self):
        sent = self.make()
        sent.pdf_emailed = True
        sent.save()
        sent.delete()

        self.assertEqual(self.released(), [])
        self.assertEqual(self.make().invoice_number, "INV-1002")

    def test_counter_stays_at_or_above_every_number_handed_out(self):
        first = self.make()
        self.make()
        self.make()
        first.delete()

        reused = self.make()
        self.assertEqual(reused.invoice_number, "INV-1001")

        next_invoice = self.make()
        self.assertEqual(next_invoice.invoice_number, "INV-1004")
        self.assertEqual(InvoiceNumberSequence.objects.get(pk=1).last_number, 1004)

    def test_number_in_text_is_read_back(self):
        self.assertEqual(invoice_number_value("INV-1042"), 1042)
        self.assertIsNone(invoice_number_value("1042"))


class EmailedInvoiceDeleteTests(TestCase):
    """A bill that was emailed to a customer cannot be deleted."""

    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_superuser(
            username="admin",
            email="admin@example.com",
            password="test-password",
        )
        self.client.force_login(self.user)
        customer = Customer.objects.create(name="Sent Client", email="sent@example.com")
        self.sent = Invoice.objects.create(
            customer=customer,
            due_date=timezone.localdate(),
            final_amount="20.00",
            pdf_emailed=True,
        )
        self.draft = Invoice.objects.create(
            customer=customer,
            due_date=timezone.localdate(),
            final_amount="20.00",
        )

    def test_change_page_has_no_delete_link_for_an_emailed_invoice(self):
        response = self.client.get(
            reverse("admin:business_manager_invoice_change", args=[self.sent.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(
            response, reverse("admin:business_manager_invoice_delete", args=[self.sent.pk])
        )

    def test_delete_page_of_an_emailed_invoice_is_blocked(self):
        response = self.client.get(
            reverse("admin:business_manager_invoice_delete", args=[self.sent.pk])
        )

        self.assertEqual(response.status_code, 403)
        self.assertTrue(Invoice.objects.filter(pk=self.sent.pk).exists())

    def test_delete_post_of_an_emailed_invoice_is_blocked(self):
        response = self.client.post(
            reverse("admin:business_manager_invoice_delete", args=[self.sent.pk]),
            {"post": "yes"},
        )

        self.assertEqual(response.status_code, 403)
        self.assertTrue(Invoice.objects.filter(pk=self.sent.pk).exists())

    def test_unsent_invoice_can_still_be_deleted(self):
        response = self.client.post(
            reverse("admin:business_manager_invoice_delete", args=[self.draft.pk]),
            {"post": "yes"},
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(Invoice.objects.filter(pk=self.draft.pk).exists())

    def test_bulk_delete_is_blocked_when_an_emailed_invoice_is_selected(self):
        response = self.client.post(
            reverse("admin:business_manager_invoice_changelist"),
            {
                "action": "delete_selected",
                "_selected_action": [self.sent.pk, self.draft.pk],
                "post": "yes",
            },
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(Invoice.objects.count(), 2)


class ReceiptTextParserTests(SimpleTestCase):
    def test_receipt_url_uses_the_admin_only_file_route(self):
        transaction = Transaction(receipt="receipts/2026/11/receipt.png")

        self.assertEqual(
            transaction.receipt.url,
            reverse(
                "admin:business_manager_transaction_receipt_file",
                args=["receipts/2026/11/receipt.png"],
            ),
        )

    def test_parses_receipt_totals_date_merchant_and_items(self):
        parsed = parse_receipt_text(
            """GREEN GARDEN SUPPLY
            11/09/2026
            Potting Soil 12.99
            Garden Gloves 7.01
            Subtotal 20.00
            HST 2.60
            TOTAL 22.60"""
        )

        self.assertEqual(parsed["date"], "2026-11-09")
        self.assertEqual(parsed["merchant"], "GREEN GARDEN SUPPLY")
        self.assertEqual(parsed["description"], "Potting Soil, Garden Gloves")
        self.assertEqual(parsed["subtotal"], "20.00")
        self.assertEqual(parsed["tax_amount"], "2.60")
        self.assertEqual(parsed["amount"], "22.60")
        self.assertEqual(parsed["transaction_type"], "expense")

    @patch("pytesseract.image_to_string")
    def test_extracts_receipt_fields_from_uploaded_image(self, image_to_string):
        image_buffer = BytesIO()
        Image.new("RGB", (200, 100), color="white").save(image_buffer, format="PNG")
        image = SimpleUploadedFile(
            "receipt.png",
            image_buffer.getvalue(),
            content_type="image/png",
        )
        image_to_string.return_value = (
            "GREEN GARDEN SUPPLY\n11/09/2026\nPotting Soil 12.99\n"
            "Subtotal 12.99\nHST 1.69\nTOTAL 14.68"
        )

        result = extract_receipt_image(image)

        self.assertEqual(result["merchant"], "GREEN GARDEN SUPPLY")
        self.assertEqual(result["date"], "2026-11-09")
        self.assertEqual(result["description"], "Potting Soil")
        self.assertEqual(result["subtotal"], "12.99")
        self.assertEqual(result["tax_amount"], "1.69")
        self.assertEqual(result["amount"], "14.68")
        image_to_string.assert_called_once()
        self.assertEqual(image_to_string.call_args.kwargs["config"], "--psm 4")
