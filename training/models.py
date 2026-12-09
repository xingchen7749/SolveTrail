from django.conf import settings
from django.db import models
from django.db.models import Q


class ProfileChangeVerification(models.Model):
    session = models.OneToOneField("sessions.Session", primary_key=True, on_delete=models.CASCADE, related_name="+")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    action = models.CharField(max_length=8)
    token = models.CharField(max_length=64)
    expires_at = models.DateTimeField()


class UserAvatar(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, primary_key=True, on_delete=models.CASCADE,
                                related_name="+")
    image = models.BinaryField()


class AppearancePreference(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, primary_key=True, on_delete=models.CASCADE,
                                related_name="appearance")
    mode = models.CharField(max_length=8, default="system")
    preset = models.CharField(max_length=12, default="solvetrail")
    colors = models.JSONField(default=dict)


class AdminMemberLink(models.Model):
    administrator = models.OneToOneField(settings.AUTH_USER_MODEL, primary_key=True, on_delete=models.CASCADE,
                                        related_name="+")
    member = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")


class Platform(models.TextChoices):
    CODEFORCES = "codeforces", "Codeforces"
    ATCODER = "atcoder", "AtCoder"
    LUOGU = "luogu", "洛谷"
    NOWCODER = "nowcoder", "牛客"
    LEETCODE_CN = "leetcode-cn", "力扣中国站"
    LEETCODE = "leetcode", "LeetCode 国际站"
    QOJ = "qoj", "QOJ"
    DAIMAYUAN = "daimayuan", "代码源"
    DASHOJ = "dashoj", "DashOJ"
    JISUANKE = "jisuanke", "计蒜客"
    PTA = "pta", "PTA"
    VJUDGE = "vjudge", "VJudge"


class PlatformAccount(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    platform = models.CharField(max_length=16, choices=Platform.choices)
    handle = models.CharField(max_length=100)
    handle_key = models.CharField(max_length=100)
    encrypted_session = models.TextField(blank=True, default="", editable=False)
    encrypted_api_credentials = models.TextField(blank=True, default="", editable=False)
    remote_identity = models.CharField(max_length=128, blank=True, default="", editable=False)
    sync_watermarks = models.JSONField(default=dict, blank=True, editable=False)

    class Meta:
        ordering = ["platform", "handle", "pk"]
        constraints = [
            models.UniqueConstraint(fields=["owner", "platform", "handle_key"], name="unique_oj_account")
        ]

    def __str__(self):
        return f"{self.get_platform_display()} · {self.handle}"


class AccountRating(models.Model):
    account = models.OneToOneField(PlatformAccount, primary_key=True, on_delete=models.CASCADE, related_name="rating")
    profile = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(null=True, blank=True)
    error = models.CharField(max_length=240, blank=True, default="")


class Problem(models.Model):
    platform = models.CharField(max_length=16, choices=Platform.choices)
    key = models.CharField(max_length=160)
    title = models.CharField(max_length=250, blank=True)
    url = models.URLField(max_length=1000, blank=True)
    canonical = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="aliases")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["platform", "key"], name="unique_problem_key")]

    def __str__(self):
        return self.title or self.key


class Record(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    problem = models.ForeignKey(Problem, on_delete=models.PROTECT)
    account = models.ForeignKey(PlatformAccount, on_delete=models.PROTECT, null=True, blank=True)
    identity = models.CharField(max_length=64)
    external_id = models.CharField(max_length=128, blank=True)
    verdict = models.CharField(max_length=32)
    submitted_at = models.DateTimeField(null=True, blank=True)
    original_url = models.URLField(max_length=1000, blank=True)
    sources = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = [models.F("submitted_at").desc(nulls_last=True), "-created_at", "-pk"]
        constraints = [models.UniqueConstraint(fields=["owner", "identity"], name="unique_record_identity")]

    @property
    def source_labels(self):
        labels = {"codeforces": "Codeforces API",
                  "luogu-public": "洛谷公开过题", "leetcode-public": "LeetCode 国际站公开 AC"}
        return [labels.get(source, f"{Platform(source).label} 同步" if source in Platform.values else source)
                for source in self.sources]


class CatalogProblem(models.Model):
    source = models.CharField(max_length=40)
    problem = models.ForeignKey(Problem, on_delete=models.CASCADE, related_name="public_entries")
    title = models.CharField(max_length=250)
    url = models.URLField(max_length=1000)
    tags = models.JSONField(default=list)
    difficulty = models.CharField(max_length=60, blank=True)
    scale = models.CharField(max_length=40, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["source", "problem"], name="unique_catalog_problem")]


class ProblemMetadata(models.Model):
    problem = models.ForeignKey(Problem, on_delete=models.CASCADE, related_name="metadata_entries")
    source = models.CharField(max_length=40)
    tags = models.JSONField(default=list)
    difficulty = models.CharField(max_length=60, blank=True)
    scale = models.CharField(max_length=40, blank=True)
    evidence = models.JSONField(default=dict)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["source", "problem"], name="unique_problem_metadata")]


class Contest(models.Model):
    platform = models.CharField(max_length=16, choices=Platform.choices)
    key = models.CharField(max_length=160)
    title = models.CharField(max_length=250)
    url = models.URLField(max_length=1000)
    account = models.ForeignKey(PlatformAccount, null=True, blank=True, on_delete=models.CASCADE)
    tracker_category = models.CharField(max_length=40, blank=True, db_index=True)
    tracker_labels = models.JSONField(default=list, blank=True)
    tracker_start = models.DateTimeField(null=True, blank=True)
    tracker_checked_at = models.DateTimeField(null=True, blank=True)
    tracker_seen_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["platform", "title", "pk"]
        constraints = [
            models.UniqueConstraint(fields=["platform", "key", "account"], nulls_distinct=False,
                                    name="unique_catalog_contest"),
        ]


class ContestProblem(models.Model):
    contest = models.ForeignKey(Contest, on_delete=models.CASCADE, related_name="tasks")
    problem = models.ForeignKey(Problem, on_delete=models.PROTECT)
    position = models.PositiveIntegerField()
    label = models.CharField(max_length=40)
    title = models.CharField(max_length=250)
    url = models.URLField(max_length=1000)
    difficulty = models.CharField(max_length=60, blank=True)
    difficulty_source = models.CharField(max_length=40, blank=True)
    tracker_equivalent = models.ForeignKey(Problem, null=True, blank=True, on_delete=models.SET_NULL,
                                          related_name="+")

    class Meta:
        ordering = ["position"]
        constraints = [models.UniqueConstraint(fields=["contest", "position"], name="unique_contest_position")]


class SyncJob(models.Model):
    class Status(models.TextChoices):
        QUEUED = "queued", "排队中"
        RUNNING = "running", "同步中"
        SUCCESS = "success", "已完成"
        FAILED = "failed", "失败"

    account = models.ForeignKey(PlatformAccount, on_delete=models.CASCADE, related_name="jobs")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.QUEUED)
    created_at = models.DateTimeField(auto_now_add=True)
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    fetched = models.PositiveIntegerField(default=0)
    imported = models.PositiveIntegerField(default=0)
    skipped = models.PositiveIntegerField(default=0)
    error = models.CharField(max_length=300, blank=True)
    full = models.BooleanField(default=False)
    started_at = models.DateTimeField(null=True, blank=True)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    attempt_id = models.UUIDField(null=True, editable=False)
    source_state = models.JSONField(default=dict, blank=True, editable=False)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["account"], condition=Q(status__in=["queued", "running"]),
                name="one_active_sync_per_account",
            )
        ]


class CatalogJob(models.Model):
    class Kind(models.TextChoices):
        CONTESTS = "contests", "比赛目录"
        CONTEST = "contest", "比赛题单"
        CALENDAR = "calendar", "赛事日程"
        TRACKER = "tracker", "补题 Tracker"
        PROGRESS = "progress", "参赛核验"

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True)
    account = models.ForeignKey(PlatformAccount, null=True, blank=True, on_delete=models.CASCADE)
    kind = models.CharField(max_length=12, choices=Kind.choices)
    platform = models.CharField(max_length=16, choices=Platform.choices)
    key = models.CharField(max_length=160, blank=True)
    scope = models.CharField(max_length=250)
    status = models.CharField(max_length=12, choices=SyncJob.Status.choices, default=SyncJob.Status.QUEUED)
    fetched = models.PositiveIntegerField(default=0)
    error = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    attempt_id = models.UUIDField(null=True)
    state = models.JSONField(default=dict, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    scheduled_for = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.UniqueConstraint(fields=["scope"], condition=Q(status__in=["queued", "running"]),
                                    name="one_active_catalog_scope"),
        ]


class ContestCenterSource(models.Model):
    kind = models.CharField(max_length=12, choices=CatalogJob.Kind.choices)
    platform = models.CharField(max_length=16, choices=Platform.choices)
    items = models.JSONField(default=list, blank=True)
    updated_at = models.DateTimeField(null=True, blank=True)
    attempted_at = models.DateTimeField(null=True, blank=True)
    scheduled_at = models.DateTimeField(null=True, blank=True)
    error = models.CharField(max_length=300, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["kind", "platform"], name="unique_contest_center_source"),
        ]


class ContestParticipation(models.Model):
    account = models.ForeignKey(PlatformAccount, on_delete=models.CASCADE, related_name="participations")
    key = models.CharField(max_length=160)
    title = models.CharField(max_length=250)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    attended = models.BooleanField(default=False)
    checked_at = models.DateTimeField(null=True, blank=True)
    complete = models.BooleanField(default=False)
    note = models.CharField(max_length=300, blank=True)
    evidence = models.JSONField(default=dict, blank=True)
    roster = models.JSONField(default=list, blank=True)
    hints = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-starts_at", "account_id", "key"]
        constraints = [
            models.UniqueConstraint(fields=["account", "key"], name="unique_contest_participation"),
        ]

class UserActivity(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, primary_key=True, on_delete=models.CASCADE,
                                related_name="activity_summary")
    last_active_at = models.DateTimeField(db_index=True)
    login_ip = models.GenericIPAddressField(null=True)
    login_region = models.CharField(max_length=160, blank=True)


class ActivityDay(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    day = models.DateField(db_index=True)
    views = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("user", "day"), name="activity_user_day")]


class FeatureDay(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    day = models.DateField(db_index=True)
    feature = models.CharField(max_length=32)
    uses = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("user", "day", "feature"), name="feature_user_day")]


class UpdateSchedule(models.Model):
    class Kind(models.TextChoices):
        ACCOUNTS = "accounts", "全站平台账号"
        CALENDAR = "calendar", "赛事日程"

    kind = models.CharField(max_length=12, choices=Kind.choices, primary_key=True)
    enabled = models.BooleanField(default=False)
    times = models.JSONField(default=list)
    next_at = models.DateTimeField(null=True)
    dispatched_at = models.DateTimeField(null=True)
    trigger = models.CharField(max_length=10, blank=True)
    result = models.CharField(max_length=200, blank=True)

    def __str__(self):
        return self.get_kind_display()
