from django.db import migrations

# One definition for both readers of the catalogue, Django and api-rs. Every searched word
# has to begin a word of the text: "les" must not find "singlespeed". Accents are removed
# before lower(), which leaves non-ASCII letters alone in a "C" locale.
POSTGRESQL_SQL = r"""
CREATE EXTENSION IF NOT EXISTS unaccent;
CREATE OR REPLACE FUNCTION catalogue_contains_words(haystack text, words text)
RETURNS boolean LANGUAGE sql STABLE PARALLEL SAFE AS $$
    SELECT words ~ '[[:alnum:]]' AND NOT EXISTS (
        SELECT 1
        FROM (
            -- OFFSET 0 keeps this from being worked out again for every word.
            SELECT ' ' || regexp_replace(
                lower(public.unaccent(haystack)), '[^[:alnum:]]+', ' ', 'g'
            ) AS text
            OFFSET 0
        ) AS searched,
        regexp_split_to_table(lower(public.unaccent(words)), '[^[:alnum:]]+') AS word
        WHERE strpos(searched.text, ' ' || word) = 0
    )
$$;
"""

POSTGRESQL_REVERSE_SQL = "DROP FUNCTION IF EXISTS catalogue_contains_words(text, text);"


def install(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(POSTGRESQL_SQL)


def uninstall(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(POSTGRESQL_REVERSE_SQL)


class Migration(migrations.Migration):
    dependencies = [("catalogue", "0010_longer_source_urls")]

    operations = [migrations.RunPython(install, uninstall)]
