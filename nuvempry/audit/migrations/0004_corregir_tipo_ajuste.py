from django.db import migrations

MALOS = {
    "('STOCK_ADJUSTED',)": "STOCK_ADJUSTED",
    "('SUBPRODUCT_STOCK_ADJUSTED',)": "SUBPRODUCT_STOCK_ADJUSTED",
}


def corregir(apps, schema_editor):
    Audit = apps.get_model("audit", "Audit")
    for malo, bueno in MALOS.items():
        Audit.objects.filter(event_type=malo).update(event_type=bueno)


class Migration(migrations.Migration):
    dependencies = [("audit", "0003_rellenar_copia_producto")]
    operations = [migrations.RunPython(corregir, migrations.RunPython.noop)]