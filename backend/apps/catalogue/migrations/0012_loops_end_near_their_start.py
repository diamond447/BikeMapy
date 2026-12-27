from django.db import migrations

# The rule of apps.ingestion.gpx.returns_to_start, for the versions imported when a loop had
# to end within 50 m of its start. Version content is guarded against changes, so the guard
# is off for this one statement; the table stays locked until the migration commits.
POSTGRESQL_SQL = """
ALTER TABLE catalogue_routeversion DISABLE TRIGGER catalogue_route_version_guard_trigger;
UPDATE catalogue_routeversion
SET loop_status = 'loop'
WHERE loop_status = 'point_to_point'
  AND ST_DistanceSphere(ST_StartPoint(normalized_geometry), ST_EndPoint(normalized_geometry))
      <= GREATEST(50, LEAST(300, distance_m / 10));
ALTER TABLE catalogue_routeversion ENABLE TRIGGER catalogue_route_version_guard_trigger;
"""


def widen(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(POSTGRESQL_SQL)


class Migration(migrations.Migration):
    dependencies = [("catalogue", "0011_search_contains_words")]

    # Going back leaves the wider loops: older code reads them the same way.
    operations = [migrations.RunPython(widen, migrations.RunPython.noop)]
