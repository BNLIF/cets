"""#239: the pre-shipping checklist gains a step 6 (the packing list) and the
shipping checklist a step 6 (the final Bill of Lading) — a run already at or
past that number moves one on, so it stays on the step it was on. The steps'
state keys are names, not numbers, so what was filled is kept."""

from django.db import migrations
from django.db.models import F


def shift(apps, schema_editor, by=1, start=6):
    BoxChecklist = apps.get_model("explore", "BoxChecklist")
    BoxChecklist.objects.filter(
        workflow__in=("preshipping", "shipping"), current_scene__gte=start,
    ).update(current_scene=F("current_scene") + by)


def unshift(apps, schema_editor):
    shift(apps, schema_editor, by=-1, start=7)


class Migration(migrations.Migration):

    dependencies = [
        ("explore", "0045_hwdbcomponentevent_cable_links"),
    ]

    operations = [migrations.RunPython(shift, unshift)]
