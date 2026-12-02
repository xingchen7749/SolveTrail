from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import BaseUserCreationForm, UsernameField
from django.contrib.auth.models import Group, Permission

from .credentials import numeric_uid
from .models import Platform
from .platforms import InputError, normalize_handle

class RegisterForm(BaseUserCreationForm):
    class Meta(BaseUserCreationForm.Meta):
        error_messages = {"username": {"unique": "该用户名已被使用"}}


class ConsoleUserForm(forms.ModelForm):
    class Meta:
        model = get_user_model()
        fields = ("username", "first_name", "last_name", "email", "is_active", "groups", "user_permissions")
        field_classes = {"username": UsernameField}
        labels = {"is_active": "启用账号", "groups": "权限组", "user_permissions": "直接权限"}
        help_texts = {"groups": "", "user_permissions": "", "is_active": ""}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.is_superuser:
            del self.fields["is_active"]
        self.fields["user_permissions"].queryset = Permission.objects.select_related("content_type")


class ConsoleGroupForm(forms.ModelForm):
    class Meta:
        model = Group
        fields = ("name", "permissions")
        labels = {"name": "权限组名称", "permissions": "组权限"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["permissions"].queryset = Permission.objects.select_related("content_type")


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
