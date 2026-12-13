from django.db import migrations, models


def fill_empty_addresses(apps, schema_editor):
    Customer = apps.get_model('business_manager', 'Customer')
    Customer.objects.filter(billing_address__isnull=True).update(billing_address='')
    Customer.objects.filter(service_address__isnull=True).update(service_address='')


class Migration(migrations.Migration):

    dependencies = [
        ('business_manager', '0006_customer_and_invoice_addresses'),
    ]

    operations = [
        migrations.RunPython(fill_empty_addresses, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='customer',
            name='billing_address',
            field=models.TextField(
                blank=True,
                default='',
                help_text='Where the bill goes.',
                verbose_name='Billing address',
            ),
        ),
        migrations.AlterField(
            model_name='customer',
            name='service_address',
            field=models.TextField(
                blank=True,
                default='',
                help_text='Where the work happens. Leave empty if it is the same as the billing address.',
                verbose_name='Service address',
            ),
        ),
    ]
