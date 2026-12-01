
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("agenda", "0004_separar_solicitud_vecinal"),
        migrations.swappable_dependency(
            settings.AUTH_USER_MODEL
        ),
    ]

    operations = [
        migrations.AlterField(
            model_name="historialtransiciones",
            name="funcionario",
            field=models.ForeignKey(
                to="organizations.funcionario",
                on_delete=django.db.models.deletion.PROTECT,
                db_column="id_funcionario",
                related_name="transiciones",
                null=True,
                blank=True,
            ),
        ),
        migrations.AddField(
            model_name="historialtransiciones",
            name="usuario_actor",
            field=models.ForeignKey(
                to=settings.AUTH_USER_MODEL,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="transiciones_agenda",
                null=True,
                blank=True,
            ),
        ),
    ]
