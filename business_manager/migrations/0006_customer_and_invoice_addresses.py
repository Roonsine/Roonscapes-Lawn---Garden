from django.db import migrations, models
from django.db.models import F


def copy_billing_to_service_address(apps, schema_editor):
    """The old address column was the service address, so keep it in both places."""
    Customer = apps.get_model('business_manager', 'Customer')
    Customer.objects.exclude(billing_address__isnull=True).exclude(billing_address='').update(
        service_address=F('billing_address')
    )


class Migration(migrations.Migration):

    dependencies = [
        ('business_manager', '0005_alter_transaction_receipt'),
    ]

    operations = [
        migrations.RenameField(
            model_name='customer',
            old_name='address',
            new_name='billing_address',
        ),
        migrations.AlterField(
            model_name='customer',
            name='billing_address',
            field=models.TextField(
                blank=True,
                help_text='Where the bill goes.',
                null=True,
                verbose_name='Billing address',
            ),
        ),
        migrations.AddField(
            model_name='customer',
            name='service_address',
            field=models.TextField(
                blank=True,
                help_text='Where the work happens. Leave empty if it is the same as the billing address.',
                null=True,
                verbose_name='Service address',
            ),
        ),
        migrations.RunPython(copy_billing_to_service_address, migrations.RunPython.noop),
        migrations.AddField(
            model_name='invoice',
            name='billing_address',
            field=models.TextField(
                blank=True,
                help_text='Filled from the customer when left empty.',
                null=True,
                verbose_name='Billing address',
            ),
        ),
        migrations.AddField(
            model_name='invoice',
            name='service_address',
            field=models.TextField(
                blank=True,
                help_text='Filled from the customer when left empty.',
                null=True,
                verbose_name='Service address',
            ),
        ),
    ]
