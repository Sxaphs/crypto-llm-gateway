"""Bootstrap only the supply login and database, including on existing PG volumes."""
import os
import re

import psycopg
from psycopg import sql


def bootstrap():
    password = os.environ['SUPPLY_DB_PASSWORD']
    if not re.fullmatch(r'[A-Za-z0-9._~-]+', password):
        raise ValueError('SUPPLY_DB_PASSWORD must be URL-safe; use openssl rand -hex 32')
    options = dict(host='postgres', connect_timeout=5, autocommit=True,
                   options='-c search_path=pg_catalog')
    # CREATE DATABASE requires autocommit. Hold a session lock across both steps.
    with psycopg.connect(dbname='postgres', user='postgres', **options) as conn:
        conn.execute('SELECT pg_advisory_lock(8088002)')
        role = conn.execute("""SELECT rolcanlogin AND NOT (rolsuper OR rolcreatedb OR
            rolcreaterole OR rolreplication OR rolbypassrls) AND NOT EXISTS
            (SELECT FROM pg_auth_members WHERE member = r.oid)
            FROM pg_roles r WHERE rolname = 'supply'""").fetchone()
        db = conn.execute("SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = 'supply'").fetchone()
        if (role and not role[0]) or (db and db[0] != 'supply'):
            raise RuntimeError('Unexpected supply role privileges or database owner')
        if not role:
            verifier = conn.pgconn.encrypt_password(password.encode(), b'supply', b'scram-sha-256')
            conn.execute(sql.SQL('CREATE ROLE supply LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}')
                         .format(sql.Literal(verifier.decode('ascii'))))
        if not db:
            conn.execute('CREATE DATABASE supply OWNER supply TEMPLATE template0')
        # Never rotate an existing password or take ownership of an unrelated DB.
        with psycopg.connect(dbname='supply', user='supply', password=password, **options) as supply:
            supply.execute('REVOKE ALL ON DATABASE supply FROM PUBLIC')


if __name__ == '__main__':
    bootstrap()
