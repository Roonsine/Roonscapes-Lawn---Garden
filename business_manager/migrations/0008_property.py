import django.db.models.deletion
from django.db import migrations, models


def copy_service_addresses(apps, schema_editor):
    Customer = apps.get_model('business_manager', 'Customer')
    Property = apps.get_model('business_manager', 'Property')
    Quote = apps.get_model('business_manager', 'Quote')

    customers = Customer.objects.exclude(service_address='').exclude(service_address__isnull=True)
    for customer in customers:
        address = customer.service_address
        label = address.strip().splitlines()[0][:100] or 'Main property'
        service_property = Property.objects.create(
            customer=customer,
            label=label,
            service_address=address,
        )
        Quote.objects.filter(customer=customer, property__isnull=True).update(property=service_property)


class Migration(migrations.Migration):

    dependencies = [
        ('business_manager', '0007_customer_addresses_not_null'),
    ]

    operations = [
        migrations.CreateModel(
            name='Property',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                (
                    'label',
                    models.CharField(
                        default='Main property',
                        help_text='A short name for this place, for example Home or King St rental.',
                        max_length=100,
                    ),
                ),
                ('service_address', models.TextField(verbose_name='Service address')),
                (
                    'estimated_square_footage',
                    models.PositiveIntegerField(default=0, verbose_name='Estimated square footage'),
                ),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                (
                    'customer',
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name='properties',
                        to='business_manager.customer',
                    ),
                ),
            ],
            options={
                'verbose_name': 'property',
                'verbose_name_plural': 'properties',
                'ordering': ('customer__name', 'label'),
            },
        ),
        migrations.AddField(
            model_name='quote',
            name='property',
            field=models.ForeignKey(
                blank=True,
                help_text='Where the work happens.',
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name='quotes',
                to='business_manager.property',
                verbose_name='Property',
            ),
        ),
        migrations.RunPython(copy_service_addresses, migrations.RunPython.noop),
        migrations.RemoveField(
            model_name='customer',
            name='service_address',
        ),
    ]
