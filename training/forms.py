import re
from io import BytesIO

from PIL import Image, ImageOps
from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import BaseUserCreationForm, UsernameField
from django.contrib.auth.models import Permission

from .credentials import numeric_uid
from .models import Platform
from .platforms import InputError, normalize_handle

class RegisterForm(BaseUserCreationForm):
    class Meta(BaseUserCreationForm.Meta):
        error_messages = {"username": {"unique": "该用户名已被使用"}}


class CurrentPasswordForm(forms.Form):
    old_password = forms.CharField(label="当前密码", strip=False,
                                  widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}))

    def __init__(self, user, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user

    def clean_old_password(self):
        password = self.cleaned_data["old_password"]
        if not self.user.check_password(password):
            raise forms.ValidationError("当前密码不正确，请重新输入。")
        return password


class UsernameChangeForm(forms.ModelForm):
    class Meta(RegisterForm.Meta):
        fields = ("username",)
        labels = {"username": "新用户名"}
        field_classes = {"username": UsernameField}


class AvatarForm(forms.Form):
    avatar = forms.FileField(label="选择图片", widget=forms.FileInput(attrs={
        "accept": "image/jpeg,image/png,image/webp",
    }), help_text="支持 JPEG、PNG、WebP，最大 5 MB、1600 万像素。")

    crop_zoom = forms.IntegerField(label="缩放（100% 至 400%）", min_value=100, max_value=400, initial=100,
                                   required=False, widget=forms.NumberInput(attrs={"type": "range"}))
    crop_x = forms.FloatField(label="水平位置（左至右）", min_value=0, max_value=100, initial=50, required=False,
                              widget=forms.NumberInput(attrs={"type": "range", "step": "any"}))
    crop_y = forms.FloatField(label="垂直位置（上至下）", min_value=0, max_value=100, initial=50, required=False,
                              widget=forms.NumberInput(attrs={"type": "range", "step": "any"}))

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        upload = data["avatar"]
        if upload.size > 5 * 1024 * 1024:
            self.add_error("avatar", "头像文件不能超过 5 MB。")
            return data
        try:
            with Image.open(upload, formats=("JPEG", "PNG", "WEBP")) as source:
                if source.width * source.height > 16_000_000:
                    self.add_error("avatar", "头像不能超过 1600 万像素。")
                    return data
                image = ImageOps.exif_transpose(source).convert("RGBA")
                side = max(1, min(image.size) * 100 / (data["crop_zoom"] or 100))
                x = data["crop_x"] if data["crop_x"] is not None else 50
                y = data["crop_y"] if data["crop_y"] is not None else 50
                left = (image.width - side) * (x / 100)
                top = (image.height - side) * (y / 100)
                box = (left, top, min(image.width, left + side), min(image.height, top + side))
                image = image.resize((256, 256), Image.Resampling.LANCZOS, box=box)
                image.info.clear()
                output = BytesIO()
                image.save(output, format="PNG")
                data["avatar"] = output.getvalue()
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            self.add_error("avatar", "请选择可读取的 JPEG、PNG 或 WebP 图片。")
        return data


class ConsoleUserForm(forms.ModelForm):
    class Meta:
        model = get_user_model()
        fields = ("username", "first_name", "last_name", "email", "is_active", "user_permissions")
        field_classes = {"username": UsernameField}
        labels = {"is_active": "启用账号", "user_permissions": "直接权限"}
        help_texts = {"user_permissions": "", "is_active": ""}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.is_superuser:
            del self.fields["is_active"]
        self.fields["user_permissions"].queryset = Permission.objects.select_related("content_type")


class AccountForm(forms.Form):
    platform = forms.ChoiceField(label="平台", choices=Platform.choices)
    handle = forms.CharField(
        label="平台账号", max_length=100, widget=forms.TextInput(attrs={"placeholder": "输入 OJ 用户名"}),
    )

    def clean(self):
        data = super().clean()
        if data.get("platform") and data.get("handle"):
            try:
                data["handle"], _ = normalize_handle(data["platform"], data["handle"])
                if data["platform"] in {Platform.LUOGU, Platform.NOWCODER}:
                    numeric_uid(data["handle"])
            except InputError as error:
                self.add_error("handle", str(error))
        return data

class UpdateScheduleForm(forms.Form):
    enabled = forms.BooleanField(label="启用定时更新", required=False)
    times = forms.CharField(label="每日更新时间（北京时间）", required=False, max_length=10000,
                            widget=forms.TextInput(attrs={"placeholder": "08:00, 20:30"}))

    def clean_times(self):
        raw = self.cleaned_data["times"].replace("，", ",")
        times = sorted({part.strip() for part in raw.split(",")}) if raw else []
        if any(not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value) for value in times):
            raise forms.ValidationError("请按 HH:mm 填写时间，多个时间用逗号分隔。")
        if self.cleaned_data.get("enabled") and not times:
            raise forms.ValidationError("启用定时更新至少需要一个时间。")
        return times
