from django.db import migrations, models


def create_lock(apps, schema_editor):
    lock = apps.get_model("appointments", "BookingAvailabilityLock")
    lock.objects.using(schema_editor.connection.alias).create(pk=1)


class Migration(migrations.Migration):
    dependencies = [
        ("appointments", "0002_horarioespecial"),
    ]

    operations = [
        migrations.CreateModel(
            name="BookingAvailabilityLock",
            fields=[
                ("id", models.PositiveSmallIntegerField(default=1, editable=False, primary_key=True, serialize=False)),
                ("version", models.PositiveBigIntegerField(default=0)),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(id=1),
                        name="appointments_availability_lock_singleton",
                    ),
                ],
            },
        ),
        migrations.RunPython(create_lock, migrations.RunPython.noop),
    ]
