from django.db import migrations, models

# SQLite rebuilds a table to change a column, which breaks the route triggers that
# read catalogue_routesource, and it does not enforce varchar lengths anyway. Only
# PostgreSQL needs the wider columns.
WIDEN = """
ALTER TABLE catalogue_routesource ALTER COLUMN mapy_url TYPE varchar(2000);
ALTER TABLE catalogue_sourcedenylistentry ALTER COLUMN source_url TYPE varchar(2000);
"""
NARROW = """
ALTER TABLE catalogue_routesource ALTER COLUMN mapy_url TYPE varchar(1000);
ALTER TABLE catalogue_sourcedenylistentry ALTER COLUMN source_url TYPE varchar(1000);
"""


def widen(apps, schema_editor):  # type: ignore[no-untyped-def]
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(WIDEN)


def narrow(apps, schema_editor):  # type: ignore[no-untyped-def]
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(NARROW)


class Migration(migrations.Migration):
    dependencies = [
        ("catalogue", "0009_routeversion_elevation_profile_guard"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AlterField(
                    model_name="routesource",
                    name="mapy_url",
                    field=models.URLField(max_length=2000, unique=True),
                ),
                migrations.AlterField(
                    model_name="sourcedenylistentry",
                    name="source_url",
                    field=models.URLField(max_length=2000, unique=True),
                ),
            ],
            database_operations=[migrations.RunPython(widen, narrow)],
        ),
    ]
