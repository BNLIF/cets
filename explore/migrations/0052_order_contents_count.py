from django.db import migrations


def count_typed_rows(apps, schema_editor):
    """An order's mirror row counts its typed rows as its contents (#252,
    Hajime 2026-12-03); orders typed before that rule still say 0."""
    ShipmentItem = apps.get_model("explore", "ShipmentItem")
    for oc in apps.get_model("explore", "OrderContents").objects.all():
        ShipmentItem.objects.filter(instance=oc.instance, part_id=oc.part_id).update(n_contents=len(oc.rows))


class Migration(migrations.Migration):

    dependencies = [
        ('explore', '0051_production_count_at_factory'),
    ]

    operations = [
        migrations.RunPython(count_typed_rows, migrations.RunPython.noop),
    ]
