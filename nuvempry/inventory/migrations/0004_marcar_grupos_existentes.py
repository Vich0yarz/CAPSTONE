from django.db import migrations


def marcar(apps, schema_editor):
    """Marca como grupo a todo producto que ya tiene subproductos."""
    Item = apps.get_model("inventory", "Item")
    con_hijos = Item.objects.filter(parent__isnull=False).values("parent_id")
    Item.objects.filter(pk__in=con_hijos).update(is_group=True)


class Migration(migrations.Migration):

    dependencies = [
        ("inventory", "0003_item_is_group"),
    ]

    operations = [
        migrations.RunPython(marcar, migrations.RunPython.noop),
    ]