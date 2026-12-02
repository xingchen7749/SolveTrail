from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "为本机 SolveTrail 初始化默认超级管理员。"

    def handle(self, *args, **options):
        users = get_user_model().objects
        if users.filter(is_superuser=True).exists():
            self.stdout.write("已有超级管理员，跳过初始化。")
            return

        user, created = users.get_or_create(
            username="admin",
            defaults={
                "password": lambda: make_password("admin123"),
                "is_staff": True,
                "is_superuser": True,
            },
        )
        if created:
            self.stdout.write("已创建本机超级管理员 admin。")
        elif not user.is_superuser:
            raise CommandError("用户名 admin 已被普通账号占用，请先为该账号改名。")
