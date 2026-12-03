"""Executed in the baseline app image. stdin supplies the prior schema/digests."""
import hashlib
import json
import os
import sys

import django
from django.db import connection, transaction
from psycopg import sql

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "solvetrail.settings")
django.setup()
prior = json.load(sys.stdin)
metadata = {"auth_permission", "django_content_type", "django_migrations"}
result = {}
with transaction.atomic(), connection.cursor() as cursor:
    cursor.execute("SELECT count(*) FILTER (WHERE is_superuser AND is_active AND is_staff), "
                   "count(*) FILTER (WHERE is_staff <> is_superuser OR (is_superuser AND NOT is_active)) "
                   "FROM auth_user")
    if cursor.fetchone() != (1, 0):
        print(json.dumps({"difference": "auth_user（管理员身份冲突）"}))
        sys.exit(0)
    cursor.execute("SELECT table_name, column_name FROM information_schema.columns "
                   "WHERE table_schema='public' ORDER BY table_name, ordinal_position")
    schema = {}
    for table, column in cursor:
        schema.setdefault(table, []).append(column)
    projections = schema if prior is None else {t: p["columns"] for t, p in prior.items()}
    for table, fields in projections.items():
        missing = set(fields) - set(schema.get(table, []))
        if missing:
            print(json.dumps({"difference": table + "." + sorted(missing)[0]}))
            sys.exit(0)
        # Sort the serialized projection, including duplicate rows.
        query = sql.SQL("SELECT value FROM (SELECT row_to_json(v)::text AS value FROM "
                        "(SELECT {} FROM {}) v) r ORDER BY value COLLATE \"C\"")
        digest = hashlib.sha256()
        rows = []
        with connection.connection.cursor(name="audit_" + str(len(result))) as stream:
            stream.execute(query.format(sql.SQL(",").join(map(sql.Identifier, fields)), sql.Identifier(table)))
            for (value,) in stream:
                item = hashlib.sha256(value.encode()).digest()
                if table in metadata:
                    rows.append(item.hex())
                digest.update(item)
        summary = {"columns": fields, "digest": digest.hexdigest()}
        if table in metadata:
            summary["rows"] = rows
        if prior is not None:
            same = (set(prior[table]["rows"]).issubset(rows) if table in metadata
                    else prior[table]["digest"] == summary["digest"])
            if not same:
                print(json.dumps({"difference": table}))
                sys.exit(0)
        result[table] = summary
print(json.dumps(result if prior is None else {"verified": True}))
