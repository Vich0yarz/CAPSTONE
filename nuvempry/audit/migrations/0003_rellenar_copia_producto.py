import re

from django.db import migrations


def _nombre_busqueda(titulo):
    nombre = re.sub(r"\s*\[[^\]]+\]$", "", titulo).strip()
    return nombre[:-3].strip() if nombre.endswith("...") else nombre


def rellenar(apps, schema_editor):
    Audit = apps.get_model("audit", "Audit")
    Item = apps.get_model("inventory", "Item")

    for a in Audit.objects.filter(item__isnull=True).iterator():
        titulo = a.involved.split("\n")[0].strip()
        sku = re.search(r"\[([^\]]+)\]", titulo)
        items = Item.objects.filter(company_id=a.company_id)

        if sku:
            candidatos = items.filter(code_sku=sku.group(1))
        else:
            nombre = _nombre_busqueda(titulo)
            base = items.filter(parent__isnull=True)
            candidatos = (base.filter(name_item__istartswith=nombre) if titulo.endswith("...")
                          else base.filter(name_item__iexact=nombre))

        if candidatos.count() != 1:
            continue  # ambiguo, renombrado o eliminado → queda en NULL y usa el respaldo
        it = candidatos.first()
        a.item_id = it.pk
        a.category = it.category
        a.unit_price = it.price
        a.save(update_fields=["item", "category", "unit_price"])


class Migration(migrations.Migration):
    dependencies = [
        ("audit", "0002_audit_copia_producto"),
        ("inventory", "0002_item_parent_item_price"),
    ]
    operations = [migrations.RunPython(rellenar, migrations.RunPython.noop)]