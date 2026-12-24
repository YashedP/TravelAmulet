-- What each role may use. The Job "postgres-roles" runs this after every sync, so an old and a
-- rebuilt database end up the same. Every statement can be run again.
-- A change to this file starts a sync, and with it the Job. A change to the Job alone does not:
-- Argo CD does not compare hooks. docs/platform.md, "Limits in the database", gives the reasons.

-- The API, the pipeline, the AI service, and the workers. A job that needs longer, such as an index
-- build, says so itself with SET statement_timeout.
ALTER ROLE travelamulet SET statement_timeout = '60s';
ALTER ROLE travelamulet SET idle_in_transaction_session_timeout = '60s';
ALTER ROLE travelamulet SET work_mem = '8MB';
ALTER ROLE travelamulet SET hash_mem_multiplier = 1;
ALTER ROLE travelamulet SET temp_file_limit = '1GB';

-- For anything typed by hand. It has no password, so it can only log in from inside the pod, which
-- is also where kubectl exec and kubectl port-forward arrive.
SELECT 'CREATE ROLE travelamulet_reader LOGIN'
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'travelamulet_reader') \gexec
ALTER ROLE travelamulet_reader NOSUPERUSER NOCREATEDB NOCREATEROLE CONNECTION LIMIT 3;
GRANT pg_read_all_data TO travelamulet_reader;
GRANT CONNECT ON DATABASE travelamulet TO travelamulet_reader;
ALTER ROLE travelamulet_reader SET default_transaction_read_only = on;
ALTER ROLE travelamulet_reader SET statement_timeout = '15s';
ALTER ROLE travelamulet_reader SET lock_timeout = '2s';
ALTER ROLE travelamulet_reader SET idle_in_transaction_session_timeout = '30s';
ALTER ROLE travelamulet_reader SET work_mem = '4MB';
ALTER ROLE travelamulet_reader SET hash_mem_multiplier = 1;
ALTER ROLE travelamulet_reader SET max_parallel_workers_per_gather = 0;
ALTER ROLE travelamulet_reader SET temp_file_limit = '256MB';

-- For the Collector that reads the server's own numbers. It sees statistics and no table. Without
-- pg_read_all_stats, other roles' connections have no state.
\getenv monitor_password MONITOR_PASSWORD
SELECT 'CREATE ROLE travelamulet_monitor LOGIN'
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'travelamulet_monitor') \gexec
ALTER ROLE travelamulet_monitor NOSUPERUSER NOCREATEDB NOCREATEROLE CONNECTION LIMIT 2
    PASSWORD :'monitor_password';
GRANT pg_read_all_stats TO travelamulet_monitor;
GRANT CONNECT ON DATABASE travelamulet TO travelamulet_monitor;
ALTER ROLE travelamulet_monitor SET default_transaction_read_only = on;
ALTER ROLE travelamulet_monitor SET statement_timeout = '5s';
ALTER ROLE travelamulet_monitor SET idle_in_transaction_session_timeout = '10s';
