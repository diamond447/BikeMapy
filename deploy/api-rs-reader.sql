-- The read-only role api-rs connects as: SELECT on the catalogue tables it
-- reads, nothing else (no sessions, users, reports or OAuth secrets). Run by
-- deploy/create-api-rs-reader.sh, which sets api_rs.reader and api_rs.password
-- (a SCRAM verifier) first, and by the parity tests.
--
-- Grants are dropped with their tables, so run it again after a restore or a
-- migration that recreates a table; a missing grant makes api-rs answer 503,
-- and Nginx then asks Django.
DO $$
DECLARE
    reader constant text := current_setting('api_rs.reader');
    marker constant text := 'BikeMapy api-rs reader';
    existing oid;
BEGIN
    SELECT oid INTO existing FROM pg_roles WHERE rolname = reader;
    IF existing IS NULL THEN
        EXECUTE format('CREATE ROLE %I', reader);
        EXECUTE format('COMMENT ON ROLE %I IS %L', reader, marker);
    ELSIF shobj_description(existing, 'pg_authid') IS DISTINCT FROM marker THEN
        -- Never take over a role something else created.
        RAISE EXCEPTION 'role % exists and is not the api-rs reader', reader;
    END IF;
    EXECUTE format(
        'ALTER ROLE %I WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION '
        'NOBYPASSRLS NOINHERIT PASSWORD %L',
        reader, current_setting('api_rs.password'));
    EXECUTE format('ALTER ROLE %I SET default_transaction_read_only = on', reader);
    EXECUTE format(
        'GRANT SELECT ON catalogue_category, catalogue_forumauthor, catalogue_forumpost, '
        'catalogue_forumthread, catalogue_moderationdecision, catalogue_route, '
        'catalogue_routebrowsegeometry, catalogue_routecategory, catalogue_routesource, '
        'catalogue_routesourcemerge, catalogue_routesourcepost, catalogue_routeversion, '
        'catalogue_similarityrelationship TO %I',
        reader);
END
$$;
