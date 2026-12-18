from io import BytesIO, StringIO
from unittest.mock import patch

import datetime
import shutil
import tempfile
import zipfile
from decimal import Decimal
from pathlib import Path
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, override_settings
from django.test import TestCase
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import ValidationError
from django.db.models import ProtectedError
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from django.template.loader import render_to_string
from .models import (
    BusinessProfile,
    Customer,
    Invoice,
    InvoiceNumberSequence,
    Property,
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

        invoice.subtotal = Decimal("47.50")
        invoice.save(update_fields=["subtotal"])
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

    def test_dashboard_cards_link_to_filtered_lists(self):
        response = self.client.get(reverse("admin:index"))

        metrics = {item["title"]: item for item in response.context["kpi_metrics"]}
        self.assertEqual(
            metrics["Pending Quote Requests"]["url"],
            reverse("admin:business_manager_quote_changelist") + "?status__exact=pending",
        )
        self.assertEqual(
            metrics["Outstanding Invoices"]["url"],
            reverse("admin:business_manager_invoice_changelist") + "?status__exact=unpaid",
        )
        self.assertEqual(
            metrics["Income This Month"]["url"],
            reverse("admin:business_manager_transaction_changelist") + "?transaction_type__exact=income",
        )
        self.assertContains(
            response,
            reverse("admin:business_manager_quote_changelist") + "?status__exact=pending",
        )
        self.assertContains(
            response,
            reverse("admin:business_manager_invoice_changelist") + "?status__exact=unpaid",
        )

    def test_admin_menu_has_schedule_and_business_profile_links(self):
        response = self.client.get(reverse("admin:index"))

        self.assertContains(response, reverse("admin:business_manager_quote_schedule"))
        self.assertContains(response, reverse("admin:business_manager_businessprofile_changelist"))
        self.assertContains(response, reverse("admin:auth_user_changelist"))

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
            category="Other income",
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
            category="Other income",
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
        self.assertNotContains(response, 'name="payment_method"')
        self.assertNotContains(response, 'name="paid_into_account"')
        self.assertNotContains(response, 'name="payment_reference"')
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
        self.assertContains(response, 'name="payment_method"')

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


class InvoicePaymentDetailsTests(TestCase):
    def setUp(self):
        self.customer = Customer.objects.create(name="Pay Client", email="pay@example.com")

    def test_payment_details_copy_to_income_entry_when_marked_paid(self):
        invoice = Invoice.objects.create(
            customer=self.customer,
            due_date=timezone.localdate(),
            final_amount="100.00",
            status="unpaid",
        )
        invoice.status = "paid"
        invoice.payment_method = "etransfer"
        invoice.paid_into_account = "Business chequing"
        invoice.payment_reference = "ET-12345"
        invoice.save()

        income = invoice.income_transaction
        self.assertEqual(income.payment_method, "etransfer")
        self.assertEqual(income.paid_into_account, "Business chequing")
        self.assertEqual(income.payment_reference, "ET-12345")

    def test_changing_payment_details_on_paid_invoice_updates_income_entry(self):
        invoice = Invoice.objects.create(
            customer=self.customer,
            due_date=timezone.localdate(),
            final_amount="100.00",
            status="paid",
            payment_method="cash",
            paid_into_account="Cash on hand",
            payment_reference="Paid at the door",
        )
        income = invoice.income_transaction

        invoice.payment_method = "cheque"
        invoice.paid_into_account = "Business chequing"
        invoice.payment_reference = "Cheque 204"
        invoice.save()

        income.refresh_from_db()
        self.assertEqual(income.payment_method, "cheque")
        self.assertEqual(income.paid_into_account, "Business chequing")
        self.assertEqual(income.payment_reference, "Cheque 204")

    def test_admin_can_mark_invoice_paid_with_payment_details(self):
        invoice = Invoice.objects.create(
            customer=self.customer,
            due_date=timezone.localdate(),
            final_amount="100.00",
            status="unpaid",
        )
        user_model = get_user_model()
        user = user_model.objects.create_superuser(
            username="admin",
            email="admin@example.com",
            password="test-password",
        )
        self.client.force_login(user)
        url = reverse("admin:business_manager_invoice_change", args=[invoice.pk])

        response = self.client.get(url)
        self.assertContains(response, 'name="payment_method"')
        self.assertContains(response, 'name="paid_into_account"')
        self.assertContains(response, 'name="payment_reference"')

        response = self.client.post(
            url,
            {
                "customer": self.customer.pk,
                "subtotal": "100.00",
                "tax_rate": "0.00",
                "status": "paid",
                "paid_date": timezone.localdate().isoformat(),
                "due_date": timezone.localdate().isoformat(),
                "payment_method": "cash",
                "paid_into_account": "Cash on hand",
                "payment_reference": "Paid at the door",
                "billing_address": "",
                "service_address": "",
            },
        )
        self.assertEqual(response.status_code, 302)
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, "paid")
        income = invoice.income_transaction
        self.assertEqual(income.payment_method, "cash")
        self.assertEqual(income.paid_into_account, "Cash on hand")
        self.assertEqual(income.payment_reference, "Paid at the door")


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

    def test_customer_with_an_emailed_invoice_cannot_be_deleted(self):
        customer = self.sent.customer

        response = self.client.get(
            reverse("admin:business_manager_customer_delete", args=[customer.pk])
        )
        self.assertEqual(response.status_code, 403)

        response = self.client.post(
            reverse("admin:business_manager_customer_delete", args=[customer.pk]),
            {"post": "yes"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertTrue(Customer.objects.filter(pk=customer.pk).exists())
        self.assertTrue(Invoice.objects.filter(pk=self.sent.pk).exists())

    def test_customer_with_an_emailed_invoice_has_no_delete_link(self):
        customer = self.sent.customer

        response = self.client.get(
            reverse("admin:business_manager_customer_change", args=[customer.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(
            response, reverse("admin:business_manager_customer_delete", args=[customer.pk])
        )

    def test_bulk_delete_of_a_customer_with_an_emailed_invoice_is_blocked(self):
        customer = self.sent.customer

        response = self.client.post(
            reverse("admin:business_manager_customer_changelist"),
            {"action": "delete_selected", "_selected_action": [customer.pk], "post": "yes"},
        )

        self.assertEqual(response.status_code, 403)
        self.assertTrue(Customer.objects.filter(pk=customer.pk).exists())
        self.assertEqual(Invoice.objects.count(), 2)

    def test_customer_delete_raises_outside_the_admin(self):
        with self.assertRaises(ProtectedError):
            self.sent.customer.delete()

        self.assertTrue(Customer.objects.filter(pk=self.sent.customer.pk).exists())

    def test_customer_with_only_unsent_invoices_can_be_deleted(self):
        customer = Customer.objects.create(name="Draft Client", email="draft@example.com")
        draft = Invoice.objects.create(
            customer=customer,
            due_date=timezone.localdate(),
            final_amount="15.00",
        )

        response = self.client.post(
            reverse("admin:business_manager_customer_delete", args=[customer.pk]),
            {"post": "yes"},
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(Customer.objects.filter(pk=customer.pk).exists())
        self.assertFalse(Invoice.objects.filter(pk=draft.pk).exists())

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


class BusinessProfileTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_superuser(
            username="admin",
            email="admin@example.com",
            password="test-password",
        )
        self.client.force_login(self.user)
        self.customer = Customer.objects.create(
            name="Profile Client",
            email="profile@example.com",
            billing_address="1 Main St",
        )

    def profile_url(self, profile):
        return reverse("admin:business_manager_businessprofile_change", args=[profile.pk])

    def test_profile_list_opens_the_one_profile(self):
        profile = BusinessProfile.load()

        response = self.client.get(reverse("admin:business_manager_businessprofile_changelist"))

        self.assertRedirects(response, self.profile_url(profile))

    def test_there_is_no_second_profile(self):
        BusinessProfile.load()

        response = self.client.get(reverse("admin:business_manager_businessprofile_add"))

        self.assertEqual(response.status_code, 403)

    def test_profile_saves_without_an_hst_number(self):
        profile = BusinessProfile.load()

        response = self.client.post(
            self.profile_url(profile),
            {
                "business_name": "Roonscapes Lawn & Garden",
                "email": "hello@roonscapes.ca",
                "phone": "519-555-0100",
                "address": "12 King St\nChatham, ON",
                "hst_number": "",
                "tax_rate": "0",
                "invoice_footer": "",
            },
        )

        self.assertEqual(response.status_code, 302)
        profile.refresh_from_db()
        self.assertEqual(profile.hst_number, "")
        self.assertEqual(profile.tax_rate, Decimal("0"))
        self.assertEqual(profile.address, "12 King St\nChatham, ON")
        self.assertEqual(profile.phone, "519-555-0100")

    def test_invoice_pdf_shows_the_profile_and_no_hst_when_blank(self):
        profile = BusinessProfile.load()
        profile.business_name = "Roonscapes Lawn & Garden"
        profile.address = "12 King St, Chatham, ON"
        profile.phone = "519-555-0100"
        profile.email = "hello@roonscapes.ca"
        profile.hst_number = ""
        profile.save()
        invoice = Invoice.objects.create(
            customer=self.customer,
            due_date=timezone.localdate(),
            final_amount="100.00",
        )

        html = render_to_string(
            "admin/invoice_pdf.html",
            {"invoice": invoice, "profile": profile, "line_items": [], "subtotal": invoice.subtotal},
        )

        self.assertIn("Roonscapes Lawn &amp; Garden", html)
        self.assertIn("12 King St, Chatham, ON", html)
        self.assertIn("519-555-0100", html)
        self.assertIn("hello@roonscapes.ca", html)
        self.assertNotIn("HST #", html)
        self.assertNotIn("HST (", html)

    def test_invoice_pdf_shows_hst_when_the_profile_has_a_number(self):
        profile = BusinessProfile.load()
        profile.hst_number = "123456789 RT0001"
        profile.tax_rate = Decimal("13.00")
        profile.save()
        invoice = Invoice.objects.create(
            customer=self.customer,
            due_date=timezone.localdate(),
            subtotal=Decimal("100.00"),
            tax_rate=profile.tax_rate,
        )

        html = render_to_string(
            "admin/invoice_pdf.html",
            {"invoice": invoice, "profile": profile, "line_items": [], "subtotal": invoice.subtotal},
        )

        self.assertIn("HST #: 123456789 RT0001", html)
        self.assertIn("HST (13%)", html)
        self.assertIn("$13.00", html)
        self.assertIn("$113.00", html)

    def test_invoice_pdf_uses_the_custom_footer(self):
        profile = BusinessProfile.load()
        profile.invoice_footer = "Pay by cash or e-transfer."
        profile.save()
        invoice = Invoice.objects.create(
            customer=self.customer,
            due_date=timezone.localdate(),
            final_amount="50.00",
        )

        html = render_to_string(
            "admin/invoice_pdf.html",
            {"invoice": invoice, "profile": profile, "line_items": [], "subtotal": invoice.subtotal},
        )

        self.assertIn("Pay by cash or e-transfer.", html)
        self.assertNotIn("Roonsine@roonscapeslawngarden.com", html)


class InvoiceTaxTests(TestCase):
    def setUp(self):
        self.customer = Customer.objects.create(name="Tax Client", email="tax@example.com")

    def make(self, **kwargs):
        return Invoice.objects.create(
            customer=self.customer,
            due_date=timezone.localdate(),
            **kwargs,
        )

    def test_no_tax_by_default(self):
        invoice = self.make(final_amount="100.00")

        self.assertEqual(invoice.subtotal, Decimal("100.00"))
        self.assertEqual(invoice.tax_rate, Decimal("0.00"))
        self.assertEqual(invoice.tax_amount, Decimal("0.00"))
        self.assertEqual(invoice.final_amount, Decimal("100.00"))

    def test_tax_is_added_to_the_subtotal(self):
        invoice = self.make(subtotal=Decimal("100.00"), tax_rate=Decimal("13.00"))

        self.assertEqual(invoice.tax_amount, Decimal("13.00"))
        self.assertEqual(invoice.final_amount, Decimal("113.00"))

    def test_tax_rounds_to_the_nearest_cent(self):
        invoice = self.make(subtotal=Decimal("99.99"), tax_rate=Decimal("13.00"))

        self.assertEqual(invoice.tax_amount, Decimal("13.00"))
        self.assertEqual(invoice.final_amount, Decimal("112.99"))

    def test_changing_the_subtotal_changes_tax_and_total(self):
        invoice = self.make(subtotal=Decimal("100.00"), tax_rate=Decimal("13.00"))

        invoice.subtotal = Decimal("200.00")
        invoice.save()
        invoice.refresh_from_db()

        self.assertEqual(invoice.tax_amount, Decimal("26.00"))
        self.assertEqual(invoice.final_amount, Decimal("226.00"))

    def test_admin_add_form_starts_with_the_profile_rate(self):
        profile = BusinessProfile.load()
        profile.tax_rate = Decimal("13.00")
        profile.save()
        user_model = get_user_model()
        user = user_model.objects.create_superuser(
            username="admin",
            email="admin@example.com",
            password="test-password",
        )
        self.client.force_login(user)

        response = self.client.get(reverse("admin:business_manager_invoice_add"))

        self.assertEqual(response.status_code, 200)
        form = response.context["adminform"].form
        self.assertEqual(Decimal(str(form["tax_rate"].value())), Decimal("13.00"))


class PropertyLabelTests(TestCase):
    def setUp(self):
        self.customer = Customer.objects.create(
            name="Jane Doe",
            email="jane@example.com",
            billing_address="5 King St, Chatham",
        )

    def test_label_is_filled_from_customer_name_and_address(self):
        prop = Property.objects.create(
            customer=self.customer,
            service_address="12 Oak St\nChatham, ON N7L 1A1",
        )

        self.assertEqual(prop.label, "Jane Doe - 12 Oak St Chatham, ON N7L 1A1")

    def test_custom_label_is_kept(self):
        prop = Property.objects.create(
            customer=self.customer,
            service_address="12 Oak St, Chatham",
            label="Rental on Oak",
        )

        self.assertEqual(prop.label, "Rental on Oak")

    def test_clearing_a_label_fills_it_again(self):
        prop = Property.objects.create(
            customer=self.customer,
            service_address="12 Oak St, Chatham",
            label="Home",
        )
        prop.label = "  "
        prop.save()
        prop.refresh_from_db()

        self.assertEqual(prop.label, "Jane Doe - 12 Oak St, Chatham")

    def test_long_label_is_cut_to_100_characters(self):
        prop = Property.objects.create(
            customer=self.customer,
            service_address="A" * 120,
        )

        self.assertEqual(len(prop.label), 100)

    def test_admin_add_autofills_blank_label_and_loads_script(self):
        user_model = get_user_model()
        user = user_model.objects.create_superuser(
            username="admin",
            email="admin@example.com",
            password="test-password",
        )
        self.client.force_login(user)
        add_url = reverse("admin:business_manager_property_add")

        response = self.client.get(add_url)
        self.assertContains(response, "business_manager/property_label.js")

        response = self.client.post(
            add_url,
            {
                "customer": self.customer.pk,
                "label": "",
                "service_address": "12 Oak St, Chatham",
                "estimated_square_footage": 0,
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Property.objects.get().label, "Jane Doe - 12 Oak St, Chatham")

        response = self.client.get(
            reverse("admin:business_manager_customer_change", args=[self.customer.pk])
        )
        self.assertContains(response, "business_manager/property_label.js")


class QuoteJobTests(TestCase):
    def setUp(self):
        self.customer = Customer.objects.create(name="Job Client", email="job@example.com")
        self.property = Property.objects.create(
            customer=self.customer,
            service_address="9 Oak St",
            label="Home",
        )
        self.start = timezone.make_aware(datetime.datetime(2026, 12, 20, 9, 0))

    def make(self, **kwargs):
        defaults = {
            "customer": self.customer,
            "property": self.property,
            "service_type": "Basic Cut",
            "estimated_total": Decimal("50.00"),
            "scheduled_start": self.start,
            "scheduled_end": self.start + datetime.timedelta(hours=1),
        }
        defaults.update(kwargs)
        return Quote.objects.create(**defaults)

    def test_marking_done_records_the_completion_time(self):
        quote = self.make()
        self.assertIsNone(quote.completed_at)

        quote.job_status = "done"
        quote.save()
        quote.refresh_from_db()

        self.assertEqual(quote.job_status, "done")
        self.assertIsNotNone(quote.completed_at)

    def test_cancelled_and_no_show_jobs_do_not_clash(self):
        self.make(job_status="cancelled")
        self.make(
            scheduled_start=self.start + datetime.timedelta(minutes=30),
            scheduled_end=self.start + datetime.timedelta(minutes=90),
            job_status="no_show",
        )

        clashes = Quote.schedule_clashes(self.start, self.start + datetime.timedelta(hours=1))

        self.assertEqual(list(clashes), [])

    def test_done_weekly_job_books_the_next_visit(self):
        quote = self.make(service_frequency="weekly")
        quote.job_status = "done"
        quote.save()

        next_visit = quote.book_next_visit()

        self.assertIsNotNone(next_visit)
        self.assertEqual(next_visit.scheduled_start, self.start + datetime.timedelta(days=7))
        self.assertEqual(next_visit.scheduled_end, self.start + datetime.timedelta(days=7, hours=1))
        self.assertEqual(next_visit.job_status, "booked")
        self.assertEqual(next_visit.service_frequency, "weekly")
        self.assertEqual(next_visit.customer, self.customer)
        self.assertEqual(next_visit.property, self.property)
        self.assertEqual(next_visit.estimated_total, quote.estimated_total)

    def test_next_visit_times_for_each_frequency(self):
        for frequency, days in (("weekly", 7), ("biweekly", 14), ("monthly", 30)):
            Quote.objects.all().delete()
            quote = self.make(service_frequency=frequency)
            quote.job_status = "done"
            quote.save()

            next_visit = quote.book_next_visit()

            self.assertEqual(next_visit.scheduled_start, self.start + datetime.timedelta(days=days))

    def test_next_visit_is_not_duplicated(self):
        quote = self.make(service_frequency="biweekly")
        quote.job_status = "done"
        quote.save()

        first = quote.book_next_visit()
        second = quote.book_next_visit()

        self.assertIsNotNone(first)
        self.assertIsNone(second)
        self.assertEqual(Quote.objects.count(), 2)

    def test_repeat_stops_after_repeat_until(self):
        last_day = timezone.localtime(self.start).date() + datetime.timedelta(days=6)
        quote = self.make(service_frequency="weekly", repeat_until=last_day)
        quote.job_status = "done"
        quote.save()

        self.assertIsNone(quote.book_next_visit())

    def test_one_off_job_books_no_next_visit(self):
        quote = self.make()
        quote.job_status = "done"
        quote.save()

        self.assertIsNone(quote.book_next_visit())

    def test_quote_form_has_the_job_section(self):
        user_model = get_user_model()
        user = user_model.objects.create_superuser(
            username="admin",
            email="admin@example.com",
            password="test-password",
        )
        self.client.force_login(user)
        quote = self.make()

        response = self.client.get(
            reverse("admin:business_manager_quote_change", args=[quote.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="job_status"')
        self.assertContains(response, 'name="service_frequency"')
        self.assertContains(response, 'name="repeat_until"')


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


class TransactionCategoryTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        user = user_model.objects.create_superuser(
            username="admin",
            email="admin@example.com",
            password="test-password",
        )
        self.client.force_login(user)

    def test_add_form_has_grouped_category_dropdown(self):
        response = self.client.get(reverse("admin:business_manager_transaction_add"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="category"')
        self.assertContains(response, 'label="Income"')
        self.assertContains(response, 'label="Business overhead"')
        self.assertContains(response, "transaction_category.js")

    def test_category_must_match_transaction_type(self):
        Transaction(transaction_type="expense", category="Fuel", amount="40.00").full_clean()
        Transaction(transaction_type="income", category="Invoice payment", amount="40.00").full_clean()

        with self.assertRaises(ValidationError):
            Transaction(transaction_type="income", category="Fuel", amount="40.00").full_clean()
        with self.assertRaises(ValidationError):
            Transaction(transaction_type="expense", category="Invoice payment", amount="40.00").full_clean()

    def test_changelist_shows_category_group_column(self):
        Transaction.objects.create(transaction_type="expense", category="Fuel", amount="40.00")

        response = self.client.get(reverse("admin:business_manager_transaction_changelist"))

        self.assertContains(response, "Vehicle &amp; equipment")


class BackupCommandTests(TestCase):
    def setUp(self):
        self.temp_dir = Path(tempfile.mkdtemp(prefix="roonscapes-backup-test-"))
        self.addCleanup(shutil.rmtree, self.temp_dir, ignore_errors=True)
        self.backup_dir = self.temp_dir / "backups"
        self.media_root = self.temp_dir / "media"
        (self.media_root / "website").mkdir(parents=True)
        (self.media_root / "website" / "hero.txt").write_text("hero photo")
        receipts = self.temp_dir / "private_receipts"
        receipts.mkdir()
        (receipts / "receipt.txt").write_text("receipt photo")

        self.override = override_settings(
            BACKUP_DIR=str(self.backup_dir),
            BACKUP_COPY_DIR="",
            BACKUP_KEEP=2,
            MEDIA_ROOT=str(self.media_root),
            BASE_DIR=self.temp_dir,
        )
        self.override.enable()
        self.addCleanup(self.override.disable)

    def zips(self):
        return sorted(self.backup_dir.glob("roonscapes-backup-*.zip"))

    def test_backup_puts_database_and_files_in_one_zip(self):
        out = StringIO()

        call_command("backup", stdout=out)

        self.assertEqual(len(self.zips()), 1)
        with zipfile.ZipFile(self.zips()[0]) as archive:
            names = archive.namelist()
            self.assertIn("db.sqlite3", names)
            self.assertIn("media/website/hero.txt", names)
            self.assertIn("private_receipts/receipt.txt", names)
            self.assertEqual(archive.read("media/website/hero.txt"), b"hero photo")
            self.assertTrue(archive.read("db.sqlite3").startswith(b"SQLite format 3\x00"))
        self.assertIn("Backup saved", out.getvalue())
        self.assertEqual(list(self.backup_dir.glob("*.part")), [])

    def test_old_backups_beyond_keep_are_removed(self):
        self.backup_dir.mkdir(parents=True)
        for name in ("2026-01-01-000000", "2026-01-02-000000"):
            (self.backup_dir / f"roonscapes-backup-{name}.zip").write_bytes(b"old")

        call_command("backup", stdout=StringIO())

        names = [path.name for path in self.zips()]
        self.assertEqual(len(names), 2)
        self.assertNotIn("roonscapes-backup-2026-01-01-000000.zip", names)
        self.assertIn("roonscapes-backup-2026-01-02-000000.zip", names)

    def test_bad_target_folder_gives_a_clear_error(self):
        blocker = self.temp_dir / "blocker"
        blocker.write_text("not a folder")

        with self.assertRaises(CommandError):
            call_command("backup", target=str(blocker / "sub"), stdout=StringIO())

    @patch("business_manager.management.commands.backup.os.path.ismount", return_value=True)
    def test_backup_is_copied_to_the_pc_folder(self, ismount):
        pc_dir = self.temp_dir / "pc-backups"
        pc_dir.mkdir()
        for name in ("2020-01-01-000000", "2020-01-02-000000"):
            (pc_dir / f"roonscapes-backup-{name}.zip").write_bytes(b"old")

        out = StringIO()
        with self.settings(BACKUP_COPY_DIR=str(pc_dir)):
            call_command("backup", stdout=out, stderr=StringIO())

        local_zip = self.zips()[0]
        copies = sorted(pc_dir.glob("roonscapes-backup-*.zip"))
        self.assertEqual(len(copies), 2)
        self.assertEqual(copies[-1].name, local_zip.name)
        self.assertEqual(copies[-1].read_bytes(), local_zip.read_bytes())
        self.assertNotIn("roonscapes-backup-2020-01-01-000000.zip", [p.name for p in copies])
        self.assertIn("Backup copied to", out.getvalue())

    @patch("business_manager.management.commands.backup.os.path.ismount", return_value=False)
    def test_copy_is_skipped_when_pc_folder_is_not_mounted(self, ismount):
        pc_dir = self.temp_dir / "pc-backups"
        pc_dir.mkdir()

        err = StringIO()
        with self.settings(BACKUP_COPY_DIR=str(pc_dir)):
            call_command("backup", stdout=StringIO(), stderr=err)

        self.assertIn("not mounted", err.getvalue())
        self.assertEqual(list(pc_dir.glob("*.zip")), [])
        self.assertEqual(len(self.zips()), 1)

    def test_copy_is_skipped_when_pc_folder_is_missing(self):
        err = StringIO()
        with self.settings(BACKUP_COPY_DIR=str(self.temp_dir / "missing")):
            call_command("backup", stdout=StringIO(), stderr=err)

        self.assertIn("not available", err.getvalue())
        self.assertEqual(len(self.zips()), 1)


class InvoiceReminderTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_superuser(
            username="admin",
            email="admin@example.com",
            password="test-password",
        )
        self.client.force_login(self.user)
        self.profile = BusinessProfile.load()
        self.profile.business_name = "Roonscapes Lawn & Garden"
        self.profile.email = "owner@example.com"
        self.profile.phone = "519-555-0100"
        self.profile.invoice_footer = "Pay by cash or e-transfer."
        self.profile.save()
        self.customer = Customer.objects.create(
            name="Late Client",
            email="late@example.com",
        )
        self.today = timezone.localdate()
        self.overdue = Invoice.objects.create(
            customer=self.customer,
            due_date=self.today - datetime.timedelta(days=5),
            subtotal=Decimal("120.50"),
            status="unpaid",
        )

    def overdue_url(self):
        return reverse("admin:business_manager_invoice_overdue")

    def reminder_url(self, invoice):
        return reverse("admin:business_manager_invoice_send_reminder", args=[invoice.pk])

    def test_overdue_page_lists_only_unpaid_invoices_past_due_date(self):
        newer = Invoice.objects.create(
            customer=Customer.objects.create(name="Newer Client", email="newer@example.com"),
            due_date=self.today - datetime.timedelta(days=2),
            subtotal=Decimal("20.00"),
            status="unpaid",
        )
        paid = Invoice.objects.create(
            customer=Customer.objects.create(name="Paid Client", email="paid@example.com"),
            due_date=self.today - datetime.timedelta(days=9),
            subtotal=Decimal("50.00"),
            status="paid",
        )
        future = Invoice.objects.create(
            customer=Customer.objects.create(name="Future Client", email="future@example.com"),
            due_date=self.today + datetime.timedelta(days=3),
            subtotal=Decimal("30.00"),
            status="unpaid",
        )
        cancelled = Invoice.objects.create(
            customer=Customer.objects.create(name="Cancelled Client", email="cancelled@example.com"),
            due_date=self.today - datetime.timedelta(days=4),
            subtotal=Decimal("40.00"),
            status="cancelled",
        )

        response = self.client.get(self.overdue_url())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [invoice.pk for invoice in response.context["invoices"]],
            [self.overdue.pk, newer.pk],
        )
        self.assertEqual(response.context["total_owed"], Decimal("140.50"))
        self.assertContains(response, self.overdue.invoice_number)
        self.assertContains(response, newer.invoice_number)
        self.assertContains(response, "5 days")
        self.assertContains(response, "No reminder yet")
        self.assertContains(response, "Send reminder", count=2)
        self.assertNotContains(response, paid.invoice_number)
        self.assertNotContains(response, future.invoice_number)
        self.assertNotContains(response, cancelled.invoice_number)

    @patch("business_manager.models.send_mail")
    def test_send_reminder_emails_customer_and_saves_time(self, mock_send_mail):
        response = self.client.post(self.reminder_url(self.overdue))

        self.assertRedirects(response, self.overdue_url())
        mock_send_mail.assert_called_once()
        subject = mock_send_mail.call_args[0][0]
        body = mock_send_mail.call_args[0][1]
        self.assertIn(self.overdue.invoice_number, subject)
        self.assertIn("Late Client", body)
        self.assertIn(self.overdue.invoice_number, body)
        self.assertIn("$120.50", body)
        self.assertIn("5 days past due", body)
        self.assertIn("Pay by cash or e-transfer.", body)
        self.assertIn("519-555-0100", body)
        self.assertEqual(mock_send_mail.call_args[0][3], ["late@example.com"])
        self.overdue.refresh_from_db()
        self.assertIsNotNone(self.overdue.last_reminder_sent)

    @patch("business_manager.models.send_mail")
    def test_reminder_uses_default_payment_note_when_footer_is_blank(self, mock_send_mail):
        self.profile.invoice_footer = ""
        self.profile.save()

        self.overdue.send_payment_reminder()

        body = mock_send_mail.call_args[0][1]
        self.assertIn("Remit Payment via Interac e-Transfer", body)

    @patch("business_manager.models.send_mail", side_effect=Exception("Mail is down"))
    def test_failed_reminder_does_not_save_time(self, mock_send_mail):
        response = self.client.post(self.reminder_url(self.overdue), follow=True)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "could not be sent")
        self.overdue.refresh_from_db()
        self.assertIsNone(self.overdue.last_reminder_sent)

    @patch("business_manager.models.send_mail")
    def test_get_to_reminder_url_does_not_send(self, mock_send_mail):
        response = self.client.get(self.reminder_url(self.overdue))

        self.assertEqual(response.status_code, 405)
        mock_send_mail.assert_not_called()

    @patch("business_manager.models.send_mail")
    def test_reminder_is_blocked_when_invoice_is_not_overdue(self, mock_send_mail):
        future = Invoice.objects.create(
            customer=self.customer,
            due_date=self.today + datetime.timedelta(days=2),
            subtotal=Decimal("25.00"),
            status="unpaid",
        )
        self.overdue.status = "paid"
        self.overdue.save(update_fields=["status"])

        for invoice in (future, self.overdue):
            response = self.client.post(self.reminder_url(invoice), follow=True)
            self.assertContains(response, "is not overdue")

        mock_send_mail.assert_not_called()
        future.refresh_from_db()
        self.assertIsNone(future.last_reminder_sent)

    @patch("business_manager.models.send_mail")
    def test_staff_with_view_only_sees_page_but_cannot_send(self, mock_send_mail):
        user_model = get_user_model()
        viewer = user_model.objects.create_user(username="viewer", password="test-password", is_staff=True)
        viewer.user_permissions.add(Permission.objects.get(codename="view_invoice"))
        self.client.force_login(viewer)

        response = self.client.get(self.overdue_url())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.overdue.invoice_number)
        self.assertNotContains(response, "Send reminder")
        self.assertContains(response, "View only")

        response = self.client.post(self.reminder_url(self.overdue))
        self.assertEqual(response.status_code, 403)
        mock_send_mail.assert_not_called()

    def test_staff_without_invoice_permission_cannot_open_overdue_page(self):
        user_model = get_user_model()
        worker = user_model.objects.create_user(username="worker", password="test-password", is_staff=True)
        self.client.force_login(worker)

        response = self.client.get(self.overdue_url())

        self.assertEqual(response.status_code, 403)


class GuestGroupTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.guest = user_model.objects.create_user(
            username="guest",
            password="test-password",
            is_staff=True,
        )
        self.guest.groups.add(Group.objects.get(name="Guest"))
        self.client.force_login(self.guest)
        self.customer = Customer.objects.create(
            name="Guest Client",
            email="guest-client@example.com",
            billing_address="1 Main St",
        )
        self.property = Property.objects.create(
            customer=self.customer,
            service_address="1 Main St",
            label="Home",
        )
        self.quote = Quote.objects.create(
            customer=self.customer,
            property=self.property,
            service_type="Lawn Maintenance",
            estimated_total=Decimal("35.00"),
            status="pending",
        )
        self.invoice = Invoice.objects.create(
            customer=self.customer,
            due_date=timezone.localdate() - datetime.timedelta(days=3),
            subtotal=Decimal("35.00"),
            status="unpaid",
        )
        self.transaction = Transaction.objects.create(
            transaction_type="expense",
            date=timezone.localdate(),
            category="Fuel",
            amount=Decimal("10.00"),
        )

    def test_guest_group_has_only_view_permissions_on_business_tables(self):
        group = Group.objects.get(name="Guest")
        codenames = set(group.permissions.values_list("codename", flat=True))

        self.assertEqual(
            codenames,
            {"view_customer", "view_property", "view_quote", "view_invoice", "view_transaction"},
        )

    def test_guest_can_open_business_lists_and_view_pages(self):
        for model in ("customer", "property", "quote", "invoice", "transaction"):
            response = self.client.get(reverse(f"admin:business_manager_{model}_changelist"))
            self.assertEqual(response.status_code, 200, model)

        response = self.client.get(reverse("admin:business_manager_invoice_change", args=[self.invoice.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.invoice.invoice_number)
        self.assertNotContains(response, reverse("admin:business_manager_invoice_delete", args=[self.invoice.pk]))
        self.assertNotContains(response, reverse("admin:business_manager_invoice_add"))

        response = self.client.get(reverse("admin:business_manager_invoice_overdue"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.invoice.invoice_number)
        self.assertNotContains(response, "Send reminder")

    def test_guest_cannot_add_change_or_delete_records(self):
        for model in ("customer", "property", "quote", "invoice", "transaction"):
            response = self.client.get(reverse(f"admin:business_manager_{model}_add"))
            self.assertEqual(response.status_code, 403, model)

        response = self.client.post(
            reverse("admin:business_manager_invoice_change", args=[self.invoice.pk]),
            {
                "customer": self.customer.pk,
                "due_date": self.invoice.due_date.isoformat(),
                "subtotal": "999.00",
                "tax_rate": "0.00",
                "status": "unpaid",
            },
        )
        self.assertEqual(response.status_code, 403)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.subtotal, Decimal("35.00"))

        response = self.client.post(
            reverse("admin:business_manager_invoice_delete", args=[self.invoice.pk]),
            {"post": "yes"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertTrue(Invoice.objects.filter(pk=self.invoice.pk).exists())

    @patch.object(Invoice, "send_billing_email")
    def test_guest_cannot_run_bulk_invoice_email_action(self, mock_email):
        response = self.client.post(
            reverse("admin:business_manager_invoice_changelist"),
            {"action": "email_selected_invoices", "_selected_action": [self.invoice.pk]},
        )

        self.assertIn(response.status_code, (200, 302))
        mock_email.assert_not_called()
        self.invoice.refresh_from_db()
        self.assertFalse(self.invoice.pdf_emailed)

    def test_guest_cannot_convert_quotes_to_invoices(self):
        response = self.client.post(
            reverse("admin:business_manager_quote_changelist"),
            {"action": "convert_quotes_to_invoices", "_selected_action": [self.quote.pk]},
        )

        self.assertIn(response.status_code, (200, 302))
        self.quote.refresh_from_db()
        self.assertEqual(self.quote.status, "pending")
        self.assertFalse(Invoice.objects.filter(originating_quote=self.quote).exists())

    def test_guest_dashboard_and_schedule_hide_change_links(self):
        response = self.client.get(reverse("admin:index"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Add entry")
        self.assertNotContains(response, reverse("admin:auth_user_changelist"))
        self.assertNotContains(response, reverse("admin:auth_group_changelist"))

        response = self.client.get(reverse("admin:business_manager_quote_schedule"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.customer.name)
        self.assertNotContains(response, "Set time")
        self.assertContains(response, "View only")

    @patch("business_manager.admin.extract_receipt_image")
    def test_guest_cannot_read_receipt_or_mark_pdf_generated(self, mock_ocr):
        receipt = SimpleUploadedFile("receipt.png", b"receipt image", content_type="image/png")
        response = self.client.post(
            reverse("admin:business_manager_transaction_receipt_ocr"),
            {"receipt": receipt},
        )
        self.assertEqual(response.status_code, 403)
        mock_ocr.assert_not_called()

        response = self.client.get(
            reverse("admin:business_manager_transaction_change", args=[self.transaction.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'id="read-receipt-button"')

        response = self.client.get(reverse("download_invoice_pdf", args=[self.invoice.pk]))
        self.assertEqual(response.status_code, 200)
        self.invoice.refresh_from_db()
        self.assertFalse(self.invoice.pdf_generated)


class CustomerOverviewTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_superuser(
            username="admin",
            email="admin@example.com",
            password="test-password",
        )
        self.client.force_login(self.user)
        self.today = timezone.localdate()
        self.now = timezone.now()
        self.customer = Customer.objects.create(
            name="Overview Client",
            email="overview@example.com",
            phone="519-555-0111",
            billing_address="1 Billing Rd, Chatham",
            notes="Gate code 1234.",
        )
        self.property = Property.objects.create(
            customer=self.customer,
            label="Main home",
            service_address="12 Oak St, Chatham",
            estimated_square_footage=5000,
        )
        self.pending_quote = Quote.objects.create(
            customer=self.customer,
            property=self.property,
            service_type="Weeding",
            estimated_total=Decimal("80.00"),
            status="pending",
            notes="Quote note text",
        )
        self.upcoming_job = Quote.objects.create(
            customer=self.customer,
            property=self.property,
            service_type="Spring Cleanup",
            estimated_total=Decimal("150.00"),
            status="converted",
            scheduled_start=self.now + datetime.timedelta(days=2),
            scheduled_end=self.now + datetime.timedelta(days=2, hours=1),
            job_status="booked",
            job_notes="Upcoming job note",
        )
        self.past_job = Quote.objects.create(
            customer=self.customer,
            property=self.property,
            service_type="Fall Cleanup",
            estimated_total=Decimal("120.00"),
            status="converted",
            scheduled_start=self.now - datetime.timedelta(days=3),
            scheduled_end=self.now - datetime.timedelta(days=3) + datetime.timedelta(hours=1),
            job_status="done",
            job_notes="Past job note",
        )
        self.overdue_invoice = Invoice.objects.create(
            customer=self.customer,
            due_date=self.today - datetime.timedelta(days=5),
            subtotal=Decimal("100.00"),
            status="unpaid",
        )
        self.future_invoice = Invoice.objects.create(
            customer=self.customer,
            due_date=self.today + datetime.timedelta(days=5),
            subtotal=Decimal("50.00"),
            status="unpaid",
        )
        self.paid_invoice = Invoice.objects.create(
            customer=self.customer,
            due_date=self.today - datetime.timedelta(days=2),
            subtotal=Decimal("200.00"),
            status="paid",
            payment_method="etransfer",
            paid_into_account="Business chequing",
            payment_reference="ET-999",
        )
        self.cancelled_invoice = Invoice.objects.create(
            customer=self.customer,
            due_date=self.today - datetime.timedelta(days=1),
            subtotal=Decimal("500.00"),
            status="cancelled",
        )

    def overview_url(self, customer=None):
        customer = customer or self.customer
        return reverse("admin:business_manager_customer_overview", args=[customer.pk])

    def test_overview_shows_customer_details_and_sections(self):
        response = self.client.get(self.overview_url())

        self.assertEqual(response.status_code, 200)
        for text in (
            "Overview Client",
            "overview@example.com",
            "519-555-0111",
            "1 Billing Rd, Chatham",
            "Gate code 1234.",
            "Main home",
            "12 Oak St, Chatham",
            "5000 sq ft",
            "Quote note text",
            "Upcoming job note",
            "Past job note",
            self.overdue_invoice.invoice_number,
            self.paid_invoice.invoice_number,
            "e-Transfer",
            "Business chequing",
            "Overdue",
        ):
            self.assertContains(response, text)

        self.assertEqual(response.context["amount_owed"], Decimal("150.00"))
        self.assertEqual(response.context["overdue_amount"], Decimal("100.00"))
        self.assertEqual(response.context["open_quotes_count"], 1)

    def test_all_quotes_are_listed_and_booked_quotes_also_appear_as_jobs(self):
        response = self.client.get(self.overview_url())

        self.assertEqual(
            {quote.pk for quote in response.context["quotes"]},
            {self.pending_quote.pk, self.upcoming_job.pk, self.past_job.pk},
        )
        self.assertEqual(
            [job.pk for job in response.context["jobs"]],
            [self.upcoming_job.pk, self.past_job.pk],
        )
        self.assertContains(response, "Spring Cleanup")
        self.assertContains(response, "Weeding")
        self.assertContains(response, "Fall Cleanup")

    def test_paid_and_cancelled_invoices_do_not_count_in_amount_owed(self):
        response = self.client.get(self.overview_url())

        self.assertEqual(response.context["amount_owed"], Decimal("150.00"))
        self.assertEqual(response.context["overdue_amount"], Decimal("100.00"))
        self.assertContains(response, "$150.00")
        self.assertContains(response, "$100.00")
        self.assertContains(response, self.cancelled_invoice.invoice_number)

    def test_empty_sections_show_short_messages(self):
        customer = Customer.objects.create(name="New Client", email="new@example.com")

        response = self.client.get(self.overview_url(customer))

        self.assertEqual(response.status_code, 200)
        for text in (
            "No properties yet.",
            "No quotes yet.",
            "No jobs yet.",
            "No invoices yet.",
        ):
            self.assertContains(response, text)
        self.assertEqual(response.context["amount_owed"], Decimal("0.00"))
        self.assertEqual(response.context["overdue_amount"], Decimal("0.00"))

    def test_staff_with_change_permission_can_save_notes_on_overview(self):
        response = self.client.post(
            self.overview_url(),
            {"notes": "New note\nSecond line"},
        )

        self.assertRedirects(response, self.overview_url())
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.notes, "New note\nSecond line")

    def test_guest_can_view_but_cannot_save_notes(self):
        user_model = get_user_model()
        guest = user_model.objects.create_user(
            username="guest",
            password="test-password",
            is_staff=True,
        )
        guest.groups.add(Group.objects.get(name="Guest"))
        self.client.force_login(guest)

        response = self.client.get(self.overview_url())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Gate code 1234.")
        self.assertNotContains(response, "Save notes")
        self.assertNotContains(response, "Edit customer")

        response = self.client.post(self.overview_url(), {"notes": "Changed"})
        self.assertEqual(response.status_code, 403)
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.notes, "Gate code 1234.")

    def test_overview_requires_login_and_view_permission(self):
        self.client.logout()
        response = self.client.get(self.overview_url())
        self.assertEqual(response.status_code, 302)
        self.assertIn("/admin/login/", response.url)

        user_model = get_user_model()
        staff = user_model.objects.create_user(
            username="staff",
            password="test-password",
            is_staff=True,
        )
        self.client.force_login(staff)
        response = self.client.get(self.overview_url())
        self.assertEqual(response.status_code, 403)

    def test_customer_list_and_edit_page_link_to_overview(self):
        response = self.client.get(reverse("admin:business_manager_customer_changelist"))
        self.assertContains(response, self.overview_url())

        response = self.client.get(
            reverse("admin:business_manager_customer_change", args=[self.customer.pk])
        )
        self.assertContains(response, self.overview_url())
        self.assertContains(response, "Open overview")
        self.assertContains(response, 'name="notes"')
