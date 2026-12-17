from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("appointments", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="HorarioEspecial",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("fecha", models.DateField(unique=True, verbose_name="Fecha")),
                (
                    "hora_apertura",
                    models.TimeField(verbose_name="Hora de apertura"),
                ),
                ("hora_cierre", models.TimeField(verbose_name="Hora de cierre")),
                (
                    "razon",
                    models.CharField(
                        blank=True,
                        max_length=255,
                        null=True,
                        verbose_name="Razón",
                    ),
                ),
            ],
            options={
                "verbose_name": "Horario especial",
                "verbose_name_plural": "Horarios especiales",
                "ordering": ("fecha",),
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(
                            ("hora_apertura__lt", models.F("hora_cierre"))
                        ),
                        name="appointments_horario_apertura_antes_cierre",
                    ),
                ],
            },
        ),
    ]
