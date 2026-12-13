from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('business_manager', '0009_quote_requested_schedule'),
    ]

    operations = [
        migrations.AddField(
            model_name='quote',
            name='scheduled_start',
            field=models.DateTimeField(
                blank=True,
                help_text='When you will start the work.',
                null=True,
                verbose_name='Scheduled start',
            ),
        ),
        migrations.AddField(
            model_name='quote',
            name='scheduled_end',
            field=models.DateTimeField(
                blank=True,
                help_text='When you expect to finish.',
                null=True,
                verbose_name='Scheduled end',
            ),
        ),
    ]
