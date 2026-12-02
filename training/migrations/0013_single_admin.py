from django.db import migrations
from django.db.models import Q


def check_existing_accounts(apps, schema_editor):
    users = apps.get_model("auth", "User").objects.using(schema_editor.connection.alias)
    admins = list(users.filter(is_superuser=True).values_list("username", flat=True))
    if len(admins) > 1:
        raise RuntimeError(f"存在多个超级管理员，请先选择唯一管理员：{', '.join(admins)}")
    invalid = users.filter(
        Q(is_staff=True, is_superuser=False)
        | Q(is_superuser=True, is_staff=False)
        | Q(is_superuser=True, is_active=False)
    ).values_list("username", flat=True)
    if invalid:
        raise RuntimeError(f"账号的职员、超级管理员或启用状态冲突：{', '.join(invalid)}")
    if not admins and users.filter(username="admin").exists():
        raise RuntimeError("用户名 admin 已被普通账号占用，请先为该账号改名。")


class Migration(migrations.Migration):
    dependencies = [
        ("training", "0012_retire_problem_bank"),
        ("auth", "0012_alter_user_first_name_max_length"),
    ]

    operations = [
        migrations.RunSQL("LOCK TABLE auth_user IN SHARE ROW EXCLUSIVE MODE", migrations.RunSQL.noop),
        migrations.RunPython(check_existing_accounts, migrations.RunPython.noop),
        migrations.RunSQL(
            """
            CREATE UNIQUE INDEX solvetrail_only_one_superuser
                ON auth_user (is_superuser) WHERE is_superuser;
            ALTER TABLE auth_user ADD CONSTRAINT solvetrail_admin_flags
                CHECK (is_staff = is_superuser AND (NOT is_superuser OR is_active));

            CREATE FUNCTION solvetrail_protect_admin() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF TG_OP = 'DELETE' THEN
                    RAISE EXCEPTION '不能删除唯一管理员' USING ERRCODE = '23514';
                END IF;
                IF NEW.id <> OLD.id OR NOT NEW.is_superuser THEN
                    RAISE EXCEPTION '不能转移或撤销唯一管理员身份' USING ERRCODE = '23514';
                END IF;
                IF OLD.password NOT LIKE '!%' AND NEW.password LIKE '!%' THEN
                    RAISE EXCEPTION '不能关闭唯一管理员的密码登录' USING ERRCODE = '23514';
                END IF;
                RETURN NEW;
            END;
            $$;
            CREATE TRIGGER solvetrail_protect_admin BEFORE UPDATE OR DELETE ON auth_user
                FOR EACH ROW WHEN (OLD.is_superuser) EXECUTE FUNCTION solvetrail_protect_admin();

            CREATE FUNCTION solvetrail_protect_admin_on_truncate() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF EXISTS (SELECT FROM auth_user WHERE is_superuser) THEN
                    RAISE EXCEPTION '不能清空包含唯一管理员的用户表' USING ERRCODE = '23514';
                END IF;
                RETURN NULL;
            END;
            $$;
            CREATE TRIGGER solvetrail_protect_admin_on_truncate BEFORE TRUNCATE ON auth_user
                FOR EACH STATEMENT EXECUTE FUNCTION solvetrail_protect_admin_on_truncate();
            """,
            """
            DROP TRIGGER solvetrail_protect_admin ON auth_user;
            DROP TRIGGER solvetrail_protect_admin_on_truncate ON auth_user;
            DROP FUNCTION solvetrail_protect_admin_on_truncate();
            DROP FUNCTION solvetrail_protect_admin();
            ALTER TABLE auth_user DROP CONSTRAINT solvetrail_admin_flags;
            DROP INDEX solvetrail_only_one_superuser;
            """,
        ),
    ]
