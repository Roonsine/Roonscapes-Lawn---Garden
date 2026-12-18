import io
from django.http import FileResponse, Http404
from django.contrib.admin.views.decorators import staff_member_required
from django.template.loader import render_to_string
from xhtml2pdf import pisa
from .models import BusinessProfile, Invoice

@staff_member_required
def download_invoice_pdf(request, invoice_id):
    """Generates the spreadsheet invoice template on the fly and streams it as a file download."""
    try:
        invoice = Invoice.objects.get(id=invoice_id)
    except Invoice.DoesNotExist:
        raise Http404("Invoice not found")

    line_items, subtotal = invoice.build_line_items()
    context_data = {
        'invoice': invoice,
        'profile': BusinessProfile.load(),
        'line_items': line_items,
        'subtotal': subtotal,
    }
    html_string = render_to_string('admin/invoice_pdf.html', context_data)
    
    # Render PDF straight into system RAM buffer
    pdf_buffer = io.BytesIO()
    pisa.CreatePDF(io.BytesIO(html_string.encode("utf-8")), dest=pdf_buffer)
    pdf_buffer.seek(0)
    
    # Mark the PDF as generated only when the user is allowed to change invoices.
    if not invoice.pdf_generated and request.user.has_perm('business_manager.change_invoice'):
        invoice.pdf_generated = True
        invoice.save()

    return FileResponse(pdf_buffer, as_attachment=True, filename=f"Invoice_{invoice.invoice_number}.pdf")
