from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('business_manager', '0008_property'),
    ]

    operations = [
        migrations.AddField(
            model_name='quote',
            name='requested_date',
            field=models.DateField(
                blank=True,
                help_text='The day the customer asked for.',
                null=True,
                verbose_name='Requested date',
            ),
        ),
        migrations.AddField(
            model_name='quote',
            name='requested_time_window',
            field=models.CharField(
                choices=[
                    ('morning', 'Morning (8 am - 12 pm)'),
                    ('afternoon', 'Afternoon (12 pm - 4 pm)'),
                    ('evening', 'Evening (4 pm - 8 pm)'),
                    ('anytime', 'Any time that day'),
                ],
                default='anytime',
                max_length=20,
                verbose_name='Requested time',
            ),
        ),
    ]
